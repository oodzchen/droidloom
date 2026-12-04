# Droidloom 架构演进与上游同步 TODO

> 记录时间：2026-12-04  
> 当前分支基线：`feat/fedora-desktop`（HEAD `eb0b246`，已合入上游至 Package release 51 `4df8af9`；本地 `main` 停留在 release 42 `df72bc9`）  
> 上游基线：`denialwm/droidloom` `main` 最新提交 `7015879`（Package release 58 之后）

---

## 0. 背景与两条直通渲染演进路线对照

Droidloom 当前的渲染链路将所有应用仍挂载在不可见的 Display 0（bootstrap display）上，依赖 `android/surfaceflinger/` 中的 30 个补丁在 `SurfaceFlinger::composite()` 内按 `METADATA_TASK_ID` 拆分子树，并维护 3 条并行的私有通道（HWC3 `all-client` 空壳、`SurfaceBridge`、`DroidloomLayers`/`DenialProtocol`）。该方案虽然实现了零拷贝直通渲染，但带来了跨端 ABI 联锁、跨 socket 排序屏障以及极高的 AOSP 升级维护成本。

目前在直通渲染路径上存在两条清晰分叉的演进路线：

| 维度 | 路线 A：标准 HWC3 Multi-Display 重构（本项目拟推进方向） | 路线 B：上游 `SurfaceFlinger as a shell` / `Frame Lanes`（`denialwm/droidloom` 现状） |
| --- | --- | --- |
| **核心思想** | 回归 AOSP Treble 标准分层：SurfaceFlinger 尽量零补丁，由标准 HWC3 (`IComposerClient` V5) 承担多屏、图层直通判定（`DEVICE`/`CLIENT`）与同步 | 将 SF 掏空成轻量壳：改造 `libgui` `BLASTBufferQueue` + SF，让 App 帧、vsync 与呈现时间经 per-layer `SOCK_SEQPACKET` frame lane 直通 presenter，绕过 SF 与 Composer |
| **上游进度** | 尚未采用 | 已于 2026-11-29 采纳 [`docs/surfaceflinger-shell.md`](https://github.com/denialwm/droidloom/blob/main/docs/surfaceflinger-shell.md)，并在 release 56–58 落地 Stage 1 与 Stage 3（SF 补丁增至 `0048`，Stage 4 计划评估自研 SF 替代进程） |
| **性能与内存** | 纯直通 0 中间拷贝；原生支持混合合成（Hybrid Composition），混合特效场景优于现状；仅可能多 1 次本机 Binder（<100 µs）或直连代理 | Stage 1 消除常规帧 SF/Composer 唤醒；Stage 3 按需启停 RenderEngine，闲置 10s 销毁可节省 ~200 MiB GPU client 内存 |
| **可维护性与扩展性** | **极高**：解除与特定 `system.img` 内部 C++/Java 符号绑定，便于跨 Android 大版本升级、多合成器适配、HDR/VRR 扩展，并为跨 ROM 复用 `vendor.img` 铺路 | **绑定加深**：新增 `libgui.so` 覆写与更多 SF 补丁，进一步强绑定自建 AOSP 工具链与特定版本内部 ABI |
| **主要风险点** | 需补齐非 Display 0（副屏）兼容性兜底（如部分国内手游/风控/支付 SDK） | 与标准 AOSP/第三方 ROM 渐行渐远，长期需独立维护庞大 `libgui`/SF 补丁集 |

---

## 第一部分：标准 HWC3 零拷贝直通渲染重构路线图

目标：在不损失纯直通渲染性能的前提下，消除 SurfaceFlinger 侵入式补丁、收敛多套私有图形协议、降低跨 Android 版本升级与多 ROM 适配成本。

### Phase 1：Gralloc / Modifier 协商下沉（消灭 `SurfaceBridge` 前置条件）

- [ ] 将宿主机 Wayland 合成器的 `zwp_linux_dmabuf_feedback_v1` 格式与 DRM modifier 偏好列表同步至 Android 侧 `minigbm`（`IAllocator` v3 / `IMapper` v5）及 NVIDIA GPU forwarding 分配器。
- [ ] 验证标准 `FramebufferSurface` 分配的 `ClientTarget` 在 AMD/Intel（Mesa）与 NVIDIA（KWin 等非线性 modifier 场景）下均可被宿主机 Wayland 合成器直接导入。
- [ ] 移除 `DroidloomNativeWindow` 与 `ScreenCaptureOutput` 对宿主机目标缓冲池的反向借用依赖。

### Phase 2：完整实现 HWC3 `Composition::Device` 硬件图层直通

- [ ] 将 [`graphics/droidloom-composer/src/hwc3.rs`](graphics/droidloom-composer/src/hwc3.rs) 与 [`graphics/droidloom-composer-aidl/`](graphics/droidloom-composer-aidl/) 从当前的 `all-client` 占位实现升级为完整的 `DEVICE` / `CLIENT` / `SOLID_COLOR` 与**混合合成（Hybrid Composition）**状态机。
- [ ] 完整映射 HWC3 标准图层状态至 Wayland 原语：
  - `setLayerBuffer`（基于 `slot` 缓存，稳态零 FD 传递）→ `linux-dmabuf` + `wp_linux_drm_syncobj_surface_v1`
  - `setLayerDisplayFrame` / `setLayerSourceCrop` → `wl_subsurface.set_position` + `wp_viewport`
  - `setLayerZOrder` / `setLayerTransform` → `wl_subsurface.place_above` + `set_buffer_transform`
  - `setLayerPlaneAlpha` / `setLayerBlendMode` / `Dataspace` → `wp_alpha_modifier_v1` + XRGB/ARGB 视图切换 + `set_opaque_region`（后续可扩展 `wp_color_management_v1`）
  - `Composition::SolidColor` → `wp_single_pixel_buffer_v1`
- [ ] 对齐 `linux-drm-syncobj` 与 HWC3 的 **N-1 `releaseFences`** 语义：提交第 N 帧时返回第 N-1 帧已物化的 `sync_file`，配合 `DRM_IOCTL_SYNCOBJ_WAIT` eventfd 处理首帧及图层销毁时的释放，消除对 `0008-droidloom-release-fences.patch` 的依赖。
- [ ] 确定跨边界传输架构并收敛协议：
  - **选项 1（极致延迟，类似 Exo/Sommelier）**：HWC3 直连宿主机受限校验型 Wayland 代理（或结合 `wp_security_context_v1` 限制全局接口），彻底消除中间私有图形协议。
  - **选项 2（严格沙箱隔离）**：保留 `droidloom-wayland`，但将现有 `SurfaceBridge` + `DroidloomLayers` + `DenialProtocol` 合并为**单一精简 HWC3 后端协议**（`SOCK_SEQPACKET`），消除跨 socket 排序屏障。

### Phase 3：Per-Window HWC3 Hotplug Display 替代 Display 0 切分

- [ ] 通过 HWC3 `onHotplug(displayId, CONNECTED)` 为每个顶层窗口提供独立 Android 逻辑显示（`DisplayDevice`）。
- [ ] 实现 **1 个预热好的隐藏空闲 Display 池**：新应用启动时直接落入已就绪的空闲 `displayId`（预先配置宿主机目标尺寸与 DPI），后台异步补池，确保冷启动速度与现状持平且避免首帧因密度变化触发 Activity 重建。
- [ ] 通过标准 HWC3 `DisplayConfiguration` / `onVsync` / 刷新率切换接口直接驱动各窗口的独立高刷、DPI 与 `WindowInsets`（支持跨异构多显示器拖拽）。
- [ ] 逐步移除 [`android/surfaceflinger/`](android/surfaceflinger/) 中的侵入式补丁（重点清理 `0001` `DroidloomNativeWindow`/`ScreenCaptureOutput`、`0003`/`0017` headless bootstrap、`0007`~`0030` `DroidloomLayers` 自建直通栈）以及 [`graphics/droidloom-composer-service/src/surface_bridge.rs`](graphics/droidloom-composer-service/src/surface_bridge.rs)。

### Phase 4：WM Shell / `TaskOrganizer` 接管窗口与副屏兼容兜底

- [ ] 评估并将 Task 生命周期同步、焦点/缩放/关闭、副屏去系统装饰条与去软键盘等能力逐步迁移至 AOSP 标准 WM Shell（`TaskOrganizer` / `DisplayAreaOrganizer` / `DisplayWindowSettings`），收窄 `services.jar` 与 `libinputflinger.so` 侵入范围。
- [ ] **副屏兼容性兜底（必须完成，防止真实使用退步）**：
  - 为硬编码 `DEFAULT_DISPLAY (0)` 或检测非主屏风控的国内手游、银行及支付类 App 提供按包名配置的“Display 0 单窗兼容模式”；
  - 在窗口管理策略中实现同 UID 附属弹窗（登录框、权限/支付弹窗）自动重路由至父 Task 所在 `displayId` 的机制。

### Phase 5：扩展能力（声明式自定义系统扩展包 & 多 ROM 兼容）

- [ ] 泛化 [`tools/droidloom-gapps/`](tools/droidloom-gapps/) 的静态校验与 `fsck.erofs` / `fakeroot` / `mkfs.erofs` 离线重打包流程，实现通用 Add-on 合入工具（支持受控 ZIP 注入 `product`/`system_ext` 独立 APK、权限 XML、字体/RRO 资源及预装屏蔽清单）。
- [ ] 在 SurfaceFlinger 达到零补丁或极简补丁后，验证将同一套 `vendor.img`（HWC3 + Gralloc + Mesa）与同代其他 AOSP 衍生 `system.img` 组合运行的可行性。

### 验收基准

- [ ] 纯直通场景保持 0 次中间 GPU 合成拷贝；混合特效场景（如游戏叠加毛玻璃弹窗）GPU 内存带宽与功耗优于重构前整窗回退基线。
- [ ] 协议切换引入的额外单帧延迟开销控制在 `< 100 µs`（方案 B）或 `0` 额外 IPC 跳数（方案 A）。
- [ ] 在 KWin、GNOME、Hyprland、Denial 下通过多屏异构高刷、连续拖拽 resize、以及典型手游/银行风控应用兼容回归。

---

## 第二部分：上游 `denialwm/droidloom` 最新进度调研与同步评估

> 调研区间：本地已合入基点 `4df8af9`（Package release 51, 2026-11-26） → 上游 `main` 最新 `7015879`（Package release 58+, 2026-12-04），共约 123 个新增提交。

### 1. 上游在直通渲染上的实际动向

上游**没有**转向标准 HWC3 解耦重构，而是顺着原有路径继续向 App 端和 SF 壳化深潜（见上游 `docs/surfaceflinger-shell.md`）：

- **Stage 1（Frame Lanes，release 56–57）**：
  - `975b50c` / `fe0708c` / `b23d754` / `ba4b2a4`：修改 `libgui` (`BLASTBufferQueue`) 与 SF（新增补丁至 `0048`），为每层建立直连 presenter 的 `SOCK_SEQPACKET` frame lane，常规换帧不再唤醒 SurfaceFlinger 和 Composer。
  - `91fff01`：Frame lanes 直接将宿主机的 vsync 与 presentation timestamps 传回 App，绕过 SF 的 vsync predictor 和 `EventThread`。
- **Stage 2 / 画质扩展（release 56–57）**：
  - `7d0e278` / `a54acfa` / `e70686b`：宽色域、HDR、YV12 与 SMPTE 170M 视频图层直通。
  - `f00ca1f`：向 App 透传输出旋转提示（Transform hint）以实现预旋转。
- **Stage 3（SF 壳化，release 56–58）**：
  - `14cc04d` / `7ea514f` / `4db8df1` / `02d5c27`：按需启动 RenderEngine，闲置 10 秒自动关闭以释放 ~200 MiB GPU client 内存；闲置 10 秒无合成释放目标缓冲。
  - `c87c535`：关闭 SF 帧统计与多余追踪。

### 2. 战略同步决策点

- **若优先同步上游最新性能/内存成果**：可直接合并上游至 `7015879`，获取 Frame Lanes + 按需 RenderEngine 的低唤醒与内存收益，同时解决下文第 4 节的 6 组本地分支重合冲突。
- **若立即启动第一部分的标准 HWC3 重构**：**不建议合入 Frame Lanes 系列提交**（避免引入 `libgui.so` 覆盖和十余个新 SF 补丁），只针对性 cherry-pick 下方“高优先级可同步项”。

### 3. 高优先级可同步的上游修复与独立功能清单

#### A. 启动、关机与桌面稳定性修复（推荐全部同步）
- [x] `0feec5c` (`f37b52f`) — *Composer: SurfaceFlinger waits for the first display at startup*（修复在 KWin 等合成器上启动时因 bootstrap display 未就绪导致 SF 崩溃重试卡 5 秒的问题）
- [ ] `d6a695d` — *supervisor: stop Android PID 1 with SIGKILL instead of waiting 10 s on uncaught SIGTERM*（**本次跳过**：与本地 `development.rs` 存在冲突）
- [ ] `feda8b4` — *ClatCoordinator tolerates host SELinux contexts on /sys/fs/bpf*（**本次跳过**：与本地 `da9830a` 在 `0001-netbpfload` 补丁存在冲突/重合）
- [x] `e7702cc` (`97e105d`) — *Sound on PipeWire before 1.6; an NVIDIA driver too old to forward is left alone*
- [x] `1fbfa76` (`e48c9b5`) — *GPU forwarding: a new device never gets a destroyed device's queues*
- [x] `122d4e7` (`7b49565`) — *A task follows the last size its window asked for*
- [ ] `a4d904c` — *Composer: ask for new targets after an idle window's pool is released*（**本次跳过**：依赖未合入的释放池改动，存在上下文冲突）
- [x] `cd31775` (`1a1e6ce`) — *Uninstalling an app removes its shared storage again*
- [ ] `b62d533` — *Android has a default alarm sound*（**本次跳过**：与本地 `.mk` 存在冲突）
- [x] `ecb8a39` (`1ffb700`) — *Launchers: an Android category, and icons that show at once*
- [x] `d1c446c` (`99ffe92`) — *Relaunching an app the host hid shows its task first*
- [x] `55ceff2` (`8109f32`) — *SystemUI joins a disabled Droidloom network again at each start*
- [ ] `e5f284a` — *Presenter: editing keys and modifiers go by symbol*（**本次跳过**：与本地 `main.rs` 存在上下文冲突）
- [x] `6fe1878` (`feb1973`) / `b30e8d8` (`2c4be5c`) / `3bd905b` (`3d98fa8`) — 软键盘可见性/输入框重连与窗口尺寸记忆修复
- [ ] `7015879` — *Droidloom starts with the session after its first start*（**本次跳过**：与多发行版安装/README 存在上下文冲突）

#### B. 高价值独立功能（按需 cherry-pick）
- [ ] **游戏手柄透传**：`518100f`、`dae0d82`（**本次跳过**：与本地 `main.rs` / `input_ffi.rs` 存在上下文冲突）
- [x] **游戏帧率跟随**：`4a2f394` (`25febca`) 已拣选（取消默认 `min_refresh_rate=Infinity` 锁死最高刷，解决 60fps 游戏在 120Hz 屏上 1–3 拍抖动问题）；`21b0cbc`（**本次跳过**：跨多文件协议冲突）
- [x] **ClearKey DRM 流媒体播放**：`8055f7d` (`d05f04e`)、[`a36ecfc`](https://github.com/denialwm/droidloom/commit/a36ecfc) (`d76a36f`)
- [x] **Play Services 定位支持**：`65fe20d` (`ada18f0`)
- [x] **GApps 构建兼容 Build Tools 37**：`3277de4` (`fabd428`)；`7866eeb` 未拣选（仅 CI 发布流程）
- [x] **直通增量与 Mesa/GPU/SystemUI/Setup 其他无冲突补丁（本次一并拣选）**：`1252937` (`10bf372` Mesa buffer age)、`be7d9f9` (`a5991d2` Direct layers 增量 damage)、`6ab1b9c` (`2c09c34` GPU server 按实例枚举设备)、`771d8ba` (`1dfa4b0` 通知图标降采样)、`132e8c2` (`99124f1` SystemUI 包可见性)、`277c82c` (`e377bb0` Mali DMA-heap 分配器)、`e22c6ff` (`6007245` `runuser` 路径兼容 `/usr/sbin`)
- [ ] **宽色域 / HDR / YV12 / 预旋转与按需 RenderEngine**（仅在决定跟进上游路线时拉取）：`7d0e278`、`a54acfa`、`e70686b`、`f00ca1f`、`14cc04d`、`4db8df1`、`02d5c27`

### 4. 与本地 `feat/fedora-desktop` 分支重合、同步时需协调的区域

本地分支此前已先行实现多项特性，合入上游时需要做代码取舍，切勿盲目覆盖：

1. **Fedora / RPM / SELinux / 多发行版打包与 GNOME 适配**
   - 上游提交：`f343232`（引入 `packaging/fedora/droidloom.cil`、RPM/DEB 转换、`DroidloomKernelConfig.cpp`、`title_bar.rs` 等）、`6a63cd7`、`7d71077`、`ec639fd`、`e22c6ff`
   - 本地提交：`2018f1d`、`da9830a`、`5f3848e`、`acd4c21`、`8d010fa`（本地有完整原生 RPM spec、更细粒度的 `droidloom_t` SELinux 域策略、firewalld 规则以及 Plasma 6 控制中心 `droidloom-settings`）
2. **MPRIS2 媒体会话桥接**
   - 上游提交：`d3b9ccf`、`d0dae4b`
   - 本地提交：`3ad2c7e`、`7499eed`、`e6eb23b`（本地已整合至 SystemUI over `HostChannel.MEDIA`）
3. **Display 0 DPI 同步**
   - 上游提交：`51919a5`（*Android's display takes the density of the largest output*）
   - 本地提交：`eb0b246`（*fix(wayland): sync Android Display 0 density with effective task DPI*）
4. **Wayland 窗口图标（`xdg_toplevel_icon_v1`）**
   - 上游提交：`a828776`
   - 本地提交：`c400a06`（及 `pr/wayland-toplevel-icon`）
5. **相机拍照与录像桥接**
   - 上游提交：`ee1a9a8`、`9403fd1`、`1552d3b`
   - 本地提交：`06bd432`、`d99884a`（含 libcamera `braun` 桥接与录像配置）
6. **构建资源限流（CPU / 内存）**
   - 上游提交：`300c0a4`
   - 本地提交：`4a6bb15`
