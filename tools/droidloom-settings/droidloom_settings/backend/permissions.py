"""Human-readable Chinese permission catalog and categorization for Android APKs."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PermissionInfo:
    """User-friendly metadata for an Android permission constant."""

    raw: str
    title: str
    description: str
    category: str
    sensitive: bool


def _p(title: str, description: str, category: str, sensitive: bool = False) -> tuple[str, str, str, bool]:
    return (title, description, category, sensitive)


STANDARD_PERMISSIONS: dict[str, tuple[str, str, str, bool]] = {
    # 敏感 / 危险权限 & 特殊权限
    "android.permission.CAMERA": _p(
        "拍摄照片和录制视频",
        "允许应用随时使用设备相机拍照或录像。",
        "相机",
        True,
    ),
    "android.permission.RECORD_AUDIO": _p(
        "录制音频（麦克风）",
        "允许应用使用麦克风进行录音或语音通话。",
        "麦克风",
        True,
    ),
    "android.permission.ACCESS_FINE_LOCATION": _p(
        "访问精确位置",
        "通过 GPS、Wi-Fi 和基站获取您的精确位置信息。",
        "位置信息",
        True,
    ),
    "android.permission.ACCESS_COARSE_LOCATION": _p(
        "访问大致位置",
        "通过网络估算您所在的大致区域位置。",
        "位置信息",
        True,
    ),
    "android.permission.ACCESS_BACKGROUND_LOCATION": _p(
        "在后台始终访问位置",
        "即使应用未在前台使用，也允许持续读取您的位置信息。",
        "位置信息",
        True,
    ),
    "android.permission.ACCESS_MEDIA_LOCATION": _p(
        "读取照片和视频中的位置信息",
        "允许应用读取媒体文件中内嵌的拍摄地点元数据（EXIF）。",
        "位置信息",
        True,
    ),
    "android.permission.READ_CONTACTS": _p(
        "读取通讯录",
        "允许应用读取您保存的联系人姓名、号码及邮箱信息。",
        "通讯录",
        True,
    ),
    "android.permission.WRITE_CONTACTS": _p(
        "修改或新增通讯录联系人",
        "允许应用修改、添加或删除通讯录中的联系人。",
        "通讯录",
        True,
    ),
    "android.permission.GET_ACCOUNTS": _p(
        "查找设备上的账户",
        "允许应用获取设备中已登录的账户列表。",
        "通讯录",
        True,
    ),
    "android.permission.READ_CALL_LOG": _p(
        "读取通话记录",
        "允许应用查看您的呼入、呼出和未接来电记录。",
        "通话记录",
        True,
    ),
    "android.permission.WRITE_CALL_LOG": _p(
        "写入或删除通话记录",
        "允许应用修改或删除您的通话历史记录。",
        "通话记录",
        True,
    ),
    "android.permission.PROCESS_OUTGOING_CALLS": _p(
        "监控或重定向呼出电话",
        "允许应用在拨打电话时查看号码或更改拨号方式。",
        "通话记录",
        True,
    ),
    "android.permission.READ_PHONE_STATE": _p(
        "读取设备与通话状态",
        "允许应用读取本机号码、运营商信息及当前是否正在通话。",
        "电话与设备标识",
        True,
    ),
    "android.permission.READ_PHONE_NUMBERS": _p(
        "读取本机电话号码",
        "允许应用读取设备 SIM 卡上的电话号码。",
        "电话与设备标识",
        True,
    ),
    "android.permission.CALL_PHONE": _p(
        "直接拨打电话",
        "允许应用不经过拨号界面直接发起通话（可能产生费用）。",
        "电话与设备标识",
        True,
    ),
    "android.permission.ANSWER_PHONE_CALLS": _p(
        "接听来电",
        "允许应用以编程方式接听当前来电。",
        "电话与设备标识",
        True,
    ),
    "android.permission.ADD_VOICEMAIL": _p(
        "添加语音信箱留言",
        "允许应用向系统语音信箱写入留言内容。",
        "电话与设备标识",
        True,
    ),
    "android.permission.USE_SIP": _p(
        "使用网络电话（SIP）",
        "允许应用发起和接听 SIP 互联网通话。",
        "电话与设备标识",
        True,
    ),
    "android.permission.ACCEPT_HANDOVER": _p(
        "接管其他应用的通话",
        "允许在另一应用已建立通话时接续通话。",
        "电话与设备标识",
        True,
    ),
    "android.permission.READ_SMS": _p(
        "读取短信内容",
        "允许应用读取设备中存储的短信和彩信内容。",
        "短信与彩信",
        True,
    ),
    "android.permission.SEND_SMS": _p(
        "发送短信",
        "允许应用发送短信或彩信（可能产生资费或被用于验证码）。",
        "短信与彩信",
        True,
    ),
    "android.permission.RECEIVE_SMS": _p(
        "接收新短信",
        "允许应用在收到新短信时立即读取或处理消息。",
        "短信与彩信",
        True,
    ),
    "android.permission.RECEIVE_MMS": _p(
        "接收彩信",
        "允许应用监控并处理接收到的彩信。",
        "短信与彩信",
        True,
    ),
    "android.permission.RECEIVE_WAP_PUSH": _p(
        "接收 WAP 推送消息",
        "允许应用接收并处理网络运营商下发的 WAP 推送数据。",
        "短信与彩信",
        True,
    ),
    "android.permission.READ_CALENDAR": _p(
        "读取日历日程",
        "允许应用读取您日历中的日程安排和提醒信息。",
        "日历",
        True,
    ),
    "android.permission.WRITE_CALENDAR": _p(
        "新建或修改日历日程",
        "允许应用向日历添加、修改或删除日程。",
        "日历",
        True,
    ),
    "android.permission.READ_EXTERNAL_STORAGE": _p(
        "读取共享存储中的文件",
        "允许应用访问设备共享存储中的文档、照片和下载文件。",
        "文件与媒体",
        True,
    ),
    "android.permission.WRITE_EXTERNAL_STORAGE": _p(
        "修改或删除共享存储中的文件",
        "允许应用向设备共享存储写入、修改或删除文件。",
        "文件与媒体",
        True,
    ),
    "android.permission.MANAGE_EXTERNAL_STORAGE": _p(
        "管理所有文件访问权限",
        "允许应用读取和修改设备共享存储中的所有文件，权限范围极广。",
        "文件与媒体",
        True,
    ),
    "android.permission.READ_MEDIA_IMAGES": _p(
        "读取照片和图片",
        "允许应用访问设备存储中的照片和图片文件。",
        "文件与媒体",
        True,
    ),
    "android.permission.READ_MEDIA_VIDEO": _p(
        "读取视频文件",
        "允许应用访问设备存储中的视频文件。",
        "文件与媒体",
        True,
    ),
    "android.permission.READ_MEDIA_AUDIO": _p(
        "读取音乐和音频文件",
        "允许应用访问设备存储中的音乐、录音等音频文件。",
        "文件与媒体",
        True,
    ),
    "android.permission.READ_MEDIA_VISUAL_USER_SELECTED": _p(
        "读取用户选定的照片和视频",
        "允许应用访问您通过系统选择器显式授权的图片或视频。",
        "文件与媒体",
        True,
    ),
    "android.permission.BLUETOOTH_SCAN": _p(
        "扫描附近的蓝牙设备",
        "允许应用搜索并发现周围的蓝牙配件及广播信标。",
        "附近设备与蓝牙",
        True,
    ),
    "android.permission.BLUETOOTH_CONNECT": _p(
        "连接已配对的蓝牙设备",
        "允许应用与已配对的蓝牙耳机、手柄或外设通信。",
        "附近设备与蓝牙",
        True,
    ),
    "android.permission.BLUETOOTH_ADVERTISE": _p(
        "向附近设备广播蓝牙信号",
        "允许应用使设备可被附近其他蓝牙设备发现。",
        "附近设备与蓝牙",
        True,
    ),
    "android.permission.NEARBY_WIFI_DEVICES": _p(
        "发现并连接附近的 Wi-Fi 设备",
        "允许应用通过 Wi-Fi Direct/感知与周边设备建立直连。",
        "附近设备与蓝牙",
        True,
    ),
    "android.permission.UWB_RANGING": _p(
        "超宽带（UWB）测距",
        "允许应用测量与附近支持超宽带设备之间的精确距离和方向。",
        "附近设备与蓝牙",
        True,
    ),
    "android.permission.BODY_SENSORS": _p(
        "读取身体传感器数据",
        "允许应用读取心率、体温等健康监测传感器数据。",
        "健康与传感器",
        True,
    ),
    "android.permission.BODY_SENSORS_BACKGROUND": _p(
        "在后台读取身体传感器数据",
        "允许应用在后台持续采集心率等身体传感器数据。",
        "健康与传感器",
        True,
    ),
    "android.permission.ACTIVITY_RECOGNITION": _p(
        "识别健身与运动状态",
        "允许应用判断您当前是否在步行、跑步、骑行或乘车。",
        "健康与传感器",
        True,
    ),
    "android.permission.SYSTEM_ALERT_WINDOW": _p(
        "在其他应用上层显示悬浮窗",
        "允许应用在其他窗口上方绘制悬浮界面（可能遮挡其它应用）。",
        "特殊系统权限",
        True,
    ),
    "android.permission.MANAGE_OVERLAY_PERMISSION": _p(
        "管理悬浮窗显示权限",
        "允许应用请求或调整在其他应用上层显示内容的能力。",
        "特殊系统权限",
        True,
    ),
    "android.permission.REQUEST_INSTALL_PACKAGES": _p(
        "请求安装其他应用",
        "允许应用引导安装外部 APK 安装包。",
        "特殊系统权限",
        True,
    ),
    "android.permission.REQUEST_DELETE_PACKAGES": _p(
        "请求卸载应用",
        "允许应用向系统发起卸载其他应用的操作。",
        "特殊系统权限",
        True,
    ),
    "android.permission.INSTALL_PACKAGES": _p(
        "直接安装系统或第三方应用包",
        "系统级包管理安装权限（普通第三方应用通常无法获得）。",
        "特殊系统权限",
        True,
    ),
    "android.permission.DELETE_PACKAGES": _p(
        "直接卸载应用包",
        "系统级包管理卸载权限（普通第三方应用通常无法获得）。",
        "特殊系统权限",
        True,
    ),
    "android.permission.WRITE_SETTINGS": _p(
        "修改系统设置",
        "允许应用修改亮度、音量、屏幕超时等系统全局配置。",
        "特殊系统权限",
        True,
    ),
    "android.permission.PACKAGE_USAGE_STATS": _p(
        "查看应用使用情况",
        "允许应用统计您在设备上使用各个应用的时长和频率。",
        "特殊系统权限",
        True,
    ),
    "android.permission.QUERY_ALL_PACKAGES": _p(
        "读取已安装的所有应用列表",
        "允许应用查看设备上安装的全部软件清单。",
        "特殊系统权限",
        True,
    ),
    "android.permission.BIND_ACCESSIBILITY_SERVICE": _p(
        "无障碍辅助控制权限",
        "声明无障碍服务能力；开启后可读取屏幕内容并模拟点击操作。",
        "特殊系统权限",
        True,
    ),
    "android.permission.MANAGE_DEVICE_ADMINS": _p(
        "管理设备管理器权限",
        "允许请求设备管理策略（如锁屏、擦除数据等企业管理功能）。",
        "特殊系统权限",
        True,
    ),
    "android.permission.BIND_NOTIFICATION_LISTENER_SERVICE": _p(
        "读取系统通知内容",
        "允许声明通知监听服务，阅读其他应用发出的通知内容。",
        "特殊系统权限",
        True,
    ),
    "android.permission.READ_LOGS": _p(
        "读取系统日志",
        "允许读取 Android 系统运行日志（普通应用通常受限）。",
        "特殊系统权限",
        True,
    ),
    "android.permission.MOUNT_UNMOUNT_FILESYSTEMS": _p(
        "挂载或卸载文件系统",
        "允许对可移动存储执行文件系统挂载或卸载操作。",
        "特殊系统权限",
        True,
    ),
    "android.permission.WRITE_SECURE_SETTINGS": _p(
        "修改受保护的系统安全设置",
        "允许写入系统级安全配置（仅限系统特权或 ADB 授权）。",
        "特殊系统权限",
        True,
    ),
    # 常规与常用权限
    "android.permission.POST_NOTIFICATIONS": _p(
        "发送通知",
        "允许应用在系统通知区域发送提醒和消息横幅。",
        "通知与提醒",
        False,
    ),
    "android.permission.SCHEDULE_EXACT_ALARM": _p(
        "设置精确闹钟与定时任务",
        "允许应用在精确的时间点唤醒设备执行提醒或同步。",
        "通知与提醒",
        False,
    ),
    "android.permission.USE_EXACT_ALARM": _p(
        "使用精确闹钟调度",
        "允许闹钟或日程类应用按精确时间触发提醒。",
        "通知与提醒",
        False,
    ),
    "android.permission.INTERNET": _p(
        "完全的网络访问权限",
        "允许应用创建网络连接并使用互联网传输数据。",
        "网络与连接",
        False,
    ),
    "android.permission.ACCESS_NETWORK_STATE": _p(
        "查看网络连接状态",
        "允许应用检查当前是否联网以及网络类型（Wi-Fi/移动网络）。",
        "网络与连接",
        False,
    ),
    "android.permission.ACCESS_WIFI_STATE": _p(
        "查看 Wi-Fi 连接信息",
        "允许应用查看 Wi-Fi 是否开启以及已连接的无线网络状态。",
        "网络与连接",
        False,
    ),
    "android.permission.CHANGE_WIFI_STATE": _p(
        "更改 Wi-Fi 连接状态",
        "允许应用连接或断开 Wi-Fi 网络。",
        "网络与连接",
        False,
    ),
    "android.permission.CHANGE_NETWORK_STATE": _p(
        "更改网络连接状态",
        "允许应用切换或配置网络连接状态。",
        "网络与连接",
        False,
    ),
    "android.permission.CHANGE_WIFI_MULTICAST_STATE": _p(
        "接收 Wi-Fi 组播广播",
        "允许应用接收局域网内其他设备（如投屏、智能家居）的组播包。",
        "网络与连接",
        False,
    ),
    "android.permission.BLUETOOTH": _p(
        "使用经典蓝牙通信",
        "允许连接已配对蓝牙设备并收发数据（旧版兼容权限）。",
        "网络与连接",
        False,
    ),
    "android.permission.BLUETOOTH_ADMIN": _p(
        "管理蓝牙配对与设置",
        "允许发现并管理蓝牙设备配对（旧版兼容权限）。",
        "网络与连接",
        False,
    ),
    "android.permission.NFC": _p(
        "控制近场通信（NFC）",
        "允许应用读取或交换 NFC 标签及近场通信数据。",
        "网络与连接",
        False,
    ),
    "android.permission.VIBRATE": _p(
        "控制振动反馈",
        "允许应用调用设备振动马达产生触觉反馈。",
        "系统与硬件控制",
        False,
    ),
    "android.permission.FLASHLIGHT": _p(
        "控制闪光灯",
        "允许应用打开或关闭相机闪光灯。",
        "系统与硬件控制",
        False,
    ),
    "android.permission.MODIFY_AUDIO_SETTINGS": _p(
        "更改音频输出设置",
        "允许应用调整全局音量、扬声器/耳机路由等音频设置。",
        "系统与硬件控制",
        False,
    ),
    "android.permission.WAKE_LOCK": _p(
        "防止设备进入休眠",
        "允许应用在播放音视频或下载时保持处理器或屏幕唤醒。",
        "系统与后台运行",
        False,
    ),
    "android.permission.RECEIVE_BOOT_COMPLETED": _p(
        "开机自动启动",
        "允许应用在 Android 系统启动完成后自动启动后台服务。",
        "系统与后台运行",
        False,
    ),
    "android.permission.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS": _p(
        "请求忽略电池优化",
        "允许应用引导您将其加入后台省电白名单。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE": _p(
        "运行前台服务",
        "允许应用在前台保持可见任务（如音乐播放、下载）持续运行。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_DATA_SYNC": _p(
        "运行数据同步前台服务",
        "允许应用在前台持续上传、下载或同步数据。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_MEDIA_PLAYBACK": _p(
        "运行媒体播放前台服务",
        "允许应用在后台持续播放音视频并保留媒体控制栏。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_MEDIA_PROJECTION": _p(
        "运行屏幕录制/投屏前台服务",
        "允许应用在前台进行屏幕共享或录屏。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_LOCATION": _p(
        "运行定位导航前台服务",
        "允许应用在前台导航或记录运动轨迹时持续获取位置。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_CAMERA": _p(
        "运行相机前台服务",
        "允许视频通话或拍照类应用在前台服务中持续调用相机。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_MICROPHONE": _p(
        "运行麦克风前台服务",
        "允许语音通话或录音类应用在前台服务中持续使用麦克风。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_CONNECTED_DEVICE": _p(
        "运行外设连接前台服务",
        "允许应用在前台维持与蓝牙或网络硬件设备的连接。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_PHONE_CALL": _p(
        "运行通话前台服务",
        "允许语音/网络电话应用在前台维持通话连接。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_REMOTE_MESSAGING": _p(
        "运行即时通讯前台服务",
        "允许消息应用在后台收发消息并保持即时通知。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_HEALTH": _p(
        "运行健康监测前台服务",
        "允许运动与健康类应用在前台记录运动和传感器数据。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_SPECIAL_USE": _p(
        "运行特殊用途前台服务",
        "允许应用在声明特殊使用场景下运行前台服务。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_SHORT_SERVICE": _p(
        "运行短时前台服务",
        "允许应用短时间在前台完成必要收尾任务。",
        "系统与后台运行",
        False,
    ),
    "android.permission.FOREGROUND_SERVICE_SYSTEM_EXEMPTED": _p(
        "运行系统豁免前台服务",
        "允许在特定系统策略豁免下运行前台服务。",
        "系统与后台运行",
        False,
    ),
    "android.permission.USE_BIOMETRIC": _p(
        "使用生物识别验证",
        "允许应用调用系统指纹或人脸等生物识别解锁界面。",
        "安全与验证",
        False,
    ),
    "android.permission.USE_FINGERPRINT": _p(
        "使用指纹识别（旧版接口）",
        "允许应用使用指纹传感器进行身份认证。",
        "安全与验证",
        False,
    ),
    "android.permission.USE_FULL_SCREEN_INTENT": _p(
        "显示全屏通知（如来电界面）",
        "允许紧急提醒或来电类应用在锁屏或全屏状态弹出通知。",
        "通知与提醒",
        False,
    ),
    "android.permission.REORDER_TASKS": _p(
        "调整运行中的应用任务顺序",
        "允许应用将自身界面切回前台或调整任务栈顺序。",
        "界面与快捷方式",
        False,
    ),
    "android.permission.GET_TASKS": _p(
        "获取当前运行的任务列表（旧版）",
        "允许查询最近或正在运行的应用窗口信息。",
        "界面与快捷方式",
        False,
    ),
    "android.permission.EXPAND_STATUS_BAR": _p(
        "展开或收起状态栏",
        "允许应用触发系统通知面板的展开或收起。",
        "界面与快捷方式",
        False,
    ),
    "android.permission.SET_WALLPAPER": _p(
        "设置系统壁纸",
        "允许应用为您更换桌面或锁屏壁纸。",
        "界面与快捷方式",
        False,
    ),
    "android.permission.SET_WALLPAPER_HINTS": _p(
        "设置壁纸尺寸提示",
        "允许应用向系统提供壁纸显示尺寸建议。",
        "界面与快捷方式",
        False,
    ),
    "android.permission.KILL_BACKGROUND_PROCESSES": _p(
        "结束其他应用的后台进程",
        "允许清理或终止可回收的后台应用进程。",
        "系统与后台运行",
        False,
    ),
    "android.permission.HIGH_SAMPLING_RATE_SENSORS": _p(
        "高采样率读取运动传感器",
        "允许以高于 200 Hz 的频率读取陀螺仪、加速度计等数据。",
        "系统与硬件控制",
        False,
    ),
    "android.permission.DETECT_SCREEN_CAPTURE": _p(
        "检测屏幕截图操作",
        "允许应用在当前界面被截屏时收到系统通知。",
        "安全与验证",
        False,
    ),
    "android.permission.CREDENTIAL_MANAGER_SET_ORIGIN": _p(
        "代其他来源请求通行密钥凭据",
        "允许浏览器或特权应用在凭据管理器中指定调用来源。",
        "安全与验证",
        False,
    ),
    "android.permission.ACCESS_ADSERVICES_AD_ID": _p(
        "读取广告标识符",
        "允许访问系统广告服务提供的匿名广告 ID。",
        "广告与分析",
        False,
    ),
    "android.permission.ACCESS_ADSERVICES_ATTRIBUTION": _p(
        "访问广告归因接口",
        "允许应用向系统广告服务上报或查询安装归因数据。",
        "广告与分析",
        False,
    ),
    "android.permission.ACCESS_ADSERVICES_TOPICS": _p(
        "读取隐私保护兴趣主题",
        "允许应用通过 Privacy Sandbox 接口获取脱敏兴趣主题。",
        "广告与分析",
        False,
    ),
    "android.permission.ACCESS_ADSERVICES_CUSTOM_AUDIENCE": _p(
        "管理隐私保护自定义受众",
        "允许应用配置本地受众群体列表。",
        "广告与分析",
        False,
    ),
    # 桌面快捷方式 & Google / Play 服务常用权限
    "com.android.launcher.permission.INSTALL_SHORTCUT": _p(
        "创建桌面快捷方式",
        "允许应用向系统桌面添加应用快捷图标。",
        "界面与快捷方式",
        False,
    ),
    "com.android.launcher.permission.UNINSTALL_SHORTCUT": _p(
        "移除桌面快捷方式",
        "允许应用删除其创建的桌面快捷图标。",
        "界面与快捷方式",
        False,
    ),
    "com.android.vending.BILLING": _p(
        "Google Play 应用内购买",
        "允许应用通过 Google Play 结算服务处理内购或订阅。",
        "Google 服务与商店",
        False,
    ),
    "com.android.vending.CHECK_LICENSE": _p(
        "Google Play 应用授权校验",
        "允许应用向 Google Play 验证软件购买授权状态。",
        "Google 服务与商店",
        False,
    ),
    "com.google.android.c2dm.permission.RECEIVE": _p(
        "接收 Google 云端推送消息（FCM）",
        "允许应用通过 Google Play 服务接收远程通知推送。",
        "Google 服务与商店",
        False,
    ),
    "com.google.android.gms.permission.AD_ID": _p(
        "读取 Google 广告 ID",
        "允许应用读取用于分析或个性化广告的设备广告标识符。",
        "Google 服务与商店",
        False,
    ),
    "com.google.android.gms.permission.ACTIVITY_RECOGNITION": _p(
        "识别健身与运动状态（Google 服务）",
        "允许通过 Google Play 服务识别步行、骑行等活动状态。",
        "Google 服务与商店",
        False,
    ),
    "com.google.android.finsky.permission.BIND_GET_INSTALL_REFERRER_SERVICE": _p(
        "读取 Google Play 安装来源信息",
        "允许应用查询从 Google Play 商店安装时的引荐来源。",
        "Google 服务与商店",
        False,
    ),
    "com.google.android.providers.gsf.permission.READ_GSERVICES": _p(
        "读取 Google 服务框架配置",
        "允许应用读取 Google 服务框架共享的基础配置参数。",
        "Google 服务与商店",
        False,
    ),
}

_OEM_PUSH_AND_BADGE_MARKERS: tuple[tuple[str, str, str], ...] = (
    ("xiaomi", "小米推送 / 桌面角标组件", "允许应用接入小米推送通道或更新桌面角标数。"),
    ("mipush", "小米推送通道", "允许应用接收通过小米推送下发的消息。"),
    ("huawei", "华为推送 / 桌面角标组件", "允许应用接入华为 HMS 推送或更新桌面角标数。"),
    ("hihonor", "荣耀推送 / 桌面角标组件", "允许应用接入荣耀推送服务或更新桌面角标数。"),
    ("heytap", "OPPO / 一加推送组件", "允许应用接入欢太/OPPO 推送通道。"),
    ("coloros", "OPPO 桌面角标 / 系统组件", "允许应用在 ColorOS 桌面显示未读角标。"),
    ("oppo", "OPPO 桌面角标 / 推送组件", "允许应用接入 OPPO 推送或未读角标服务。"),
    ("vivo", "vivo 推送 / 桌面角标组件", "允许应用接入 vivo 推送或未读角标服务。"),
    ("bbk", "vivo / 步步高桌面角标组件", "允许应用更新桌面未读角标计数。"),
    ("meizu", "魅族推送组件", "允许应用接入魅族 Flyme 推送服务。"),
    ("sec.android", "三星桌面角标组件", "允许应用在三星桌面更新未读消息角标。"),
    ("sonyericsson", "索尼桌面角标组件", "允许应用在 Xperia 桌面更新未读消息角标。"),
    ("htc.launcher", "HTC 桌面角标组件", "允许应用在 HTC 桌面更新未读消息角标。"),
    ("anddoes.launcher", "Apex 桌面角标组件", "允许应用在第三方桌面更新未读消息角标。"),
    ("majeur.launcher", "第三方桌面角标组件", "允许应用在第三方桌面更新未读消息角标。"),
    ("me.everything", "EverythingMe 桌面角标组件", "允许应用在第三方桌面更新未读消息角标。"),
    ("asus.permission", "华硕桌面角标组件", "允许应用在华硕桌面更新未读消息角标。"),
)


def _short_perm_name(raw: str) -> str:
    return raw.rsplit(".", 1)[-1] if "." in raw else raw


def describe_permission(raw: str) -> PermissionInfo:
    """Translate an Android permission constant into a Chinese PermissionInfo."""
    cleaned = raw.strip()
    if cleaned in STANDARD_PERMISSIONS:
        title, desc, cat, sensitive = STANDARD_PERMISSIONS[cleaned]
        return PermissionInfo(
            raw=cleaned,
            title=title,
            description=desc,
            category=cat,
            sensitive=sensitive,
        )

    lower = cleaned.lower()
    short = _short_perm_name(cleaned)

    if lower.startswith("android.permission.health."):
        action = "写入" if "WRITE_" in short else "读取"
        readable = short.replace("READ_", "").replace("WRITE_", "").replace("_", " ").lower()
        return PermissionInfo(
            raw=cleaned,
            title=f"{action}健康数据（{readable}）",
            description="允许应用通过 Android Health Connect 访问或记录对应的健康指标。",
            category="健康与传感器",
            sensitive=True,
        )

    if short == "DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION":
        return PermissionInfo(
            raw=cleaned,
            title="应用内部动态广播隔离权限",
            description="AndroidX 框架自动生成的内部组件隔离权限，仅限本应用内部通信。",
            category="应用内部与组件通信",
            sensitive=False,
        )

    if short in {"MIPUSH_RECEIVE", "PUSH_PROVIDER", "PROCESS_PUSH_MSG", "PUSH_WRITE_PROVIDER"}:
        return PermissionInfo(
            raw=cleaned,
            title="厂商消息推送通道权限",
            description="允许应用在手机厂商设备上接入系统级消息推送服务（仅在本机有对应框架时生效）。",
            category="厂商推送与角标",
            sensitive=False,
        )

    if "CHANGE_BADGE" in short or "BADGE_COUNT" in short or "UPDATE_SHORTCUT_BADGE" in short:
        return PermissionInfo(
            raw=cleaned,
            title="更新桌面图标未读角标",
            description="允许应用在支持的启动器图标上显示未读消息数字角标。",
            category="厂商推送与角标",
            sensitive=False,
        )

    for marker, title, desc in _OEM_PUSH_AND_BADGE_MARKERS:
        if marker in lower:
            return PermissionInfo(
                raw=cleaned,
                title=title,
                description=desc,
                category="厂商推送与角标",
                sensitive=False,
            )

    if lower.startswith("android.permission."):
        readable = short.replace("_", " ").title()
        return PermissionInfo(
            raw=cleaned,
            title=f"系统权限：{readable}",
            description="Android 系统声明权限，建议展开原始技术名称核对具体用途。",
            category="其他系统权限",
            sensitive=False,
        )

    return PermissionInfo(
        raw=cleaned,
        title=f"应用自定义权限：{short}",
        description="由应用或其集成的 SDK 定义，用于限制内部组件或跨应用调用访问。",
        category="应用内部与组件通信",
        sensitive=False,
    )


def describe_permissions(raw_list: list[str]) -> list[PermissionInfo]:
    """Deduplicate, describe, and sort permissions (sensitive first, then standard, then internal/OEM)."""
    seen: set[str] = set()
    infos: list[PermissionInfo] = []
    for raw in raw_list:
        cleaned = raw.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        infos.append(describe_permission(cleaned))

    def _sort_key(info: PermissionInfo) -> tuple[int, str, str]:
        if info.sensitive:
            tier = 0
        elif info.category in ("应用内部与组件通信", "厂商推送与角标"):
            tier = 2
        else:
            tier = 1
        return (tier, info.category, info.title)

    infos.sort(key=_sort_key)
    return infos


def summarize_permissions(infos: list[PermissionInfo]) -> str:
    """Return a concise one-line Chinese summary suitable for a collapsed header."""
    if not infos:
        return "无需特殊权限"
    sensitive_cats: list[str] = []
    sensitive_count = 0
    for info in infos:
        if info.sensitive:
            sensitive_count += 1
            if info.category not in sensitive_cats:
                sensitive_cats.append(info.category)
    if sensitive_count > 0:
        preview = "、".join(sensitive_cats[:3])
        if len(sensitive_cats) > 3:
            preview += f" 等 {len(sensitive_cats)} 类"
        return f"共 {len(infos)} 项（含 {sensitive_count} 项敏感权限：{preview}）"
    return f"共 {len(infos)} 项常规权限，无敏感权限"
