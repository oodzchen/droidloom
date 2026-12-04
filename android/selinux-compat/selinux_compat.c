/*
 * Development-only compatibility interposer for a shared Linux kernel on
 * which no Android SELinux policy is loaded. The real libselinux remains
 * linked and supplies label-file parsing; only kernel-policy operations are
 * made permissive. Production confinement belongs to the host sandbox.
 */

#ifdef DROIDLOOM_BIONIC_STANDALONE
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdarg.h>

typedef unsigned int uid_t;
typedef unsigned int gid_t;
typedef int pid_t;
typedef unsigned int mode_t;
typedef long ssize_t;
typedef unsigned short security_class_t;

extern int *__errno(void);
#define errno (*__errno())

extern long syscall(long number, ...);
extern char *getenv(const char *name);
extern int strcmp(const char *s1, const char *s2);
extern int strncmp(const char *s1, const char *s2, size_t n);
extern size_t strlen(const char *s);
extern char *strdup(const char *s);
extern void *memmove(void *dest, const void *src, size_t n);
extern int memcmp(const void *s1, const void *s2, size_t n);

#define AT_FDCWD (-100)
#define O_RDONLY 0
#define O_CREAT 0100
#define O_CLOEXEC 02000000
#define O_TMPFILE (0x400000 | 0x4000)
#define ENOENT 2

#define MS_RDONLY 1UL
#define MS_NOSUID 2UL
#define MS_NODEV 4UL
#define MS_REMOUNT 32UL
#define MS_BIND 4096UL
#define MS_PRIVATE (1UL << 18)

#if defined(__aarch64__)
#define __NR_mount 40
#define __NR_openat 56
#define __NR_close 57
#define __NR_read 63
#define __NR_readlinkat 78
#define __NR_setresgid 149
#define __NR_geteuid 175
#else
#error "Standalone bionic build only supports aarch64"
#endif

#else
#include <selinux/android.h>
#include <selinux/selinux.h>

#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <unistd.h>
#endif

static const char kProcessContext[] = "u:r:droidloom_unconfined:s0";
static const char kServiceContext[] = "u:r:droidloom_service:s0";
static const char kFileContext[] = "u:object_r:system_file:s0";
static const char kCellMarker[] = "DROIDLOOM_CELL";
static const char kProcConfigGz[] = "/proc/config.gz";
static const char kDroidloomProcConfigGz[] = "/droidloom/proc-config.gz";

/*
 * Distributions such as Fedora omit CONFIG_IKCONFIG_PROC (/proc/config.gz) and
 * ship the kernel configuration in /boot/config-<release>. The supervisor
 * projects that file read-only at /droidloom/proc-config.gz; libvintf reads it
 * through zlib's gzopen(), which transparently accepts uncompressed input.
 */
static int openat_with_config_fallback(int dirfd, const char *path, int flags,
                                       mode_t mode) {
  int fd = (int)syscall(__NR_openat, dirfd, path, flags, mode);
  if (fd < 0 && errno == ENOENT && path != NULL &&
      strcmp(path, kProcConfigGz) == 0 && getenv(kCellMarker) != NULL) {
    int fallback = (int)syscall(__NR_openat, AT_FDCWD, kDroidloomProcConfigGz,
                                flags, mode);
    if (fallback >= 0) {
      return fallback;
    }
    errno = ENOENT;
  }
  return fd;
}

static mode_t extract_open_mode(int flags, va_list *args) {
  if ((flags & O_CREAT) != 0
#ifdef O_TMPFILE
      || (flags & O_TMPFILE) == O_TMPFILE
#endif
  ) {
    return (mode_t)va_arg(*args, int);
  }
  return 0;
}

int open(const char *path, int flags, ...) {
  va_list args;
  va_start(args, flags);
  mode_t mode = extract_open_mode(flags, &args);
  va_end(args);
  return openat_with_config_fallback(AT_FDCWD, path, flags, mode);
}

int open64(const char *path, int flags, ...) {
  va_list args;
  va_start(args, flags);
  mode_t mode = extract_open_mode(flags, &args);
  va_end(args);
  return openat_with_config_fallback(AT_FDCWD, path, flags, mode);
}

int openat(int dirfd, const char *path, int flags, ...) {
  va_list args;
  va_start(args, flags);
  mode_t mode = extract_open_mode(flags, &args);
  va_end(args);
  return openat_with_config_fallback(dirfd, path, flags, mode);
}

int openat64(int dirfd, const char *path, int flags, ...) {
  va_list args;
  va_start(args, flags);
  mode_t mode = extract_open_mode(flags, &args);
  va_end(args);
  return openat_with_config_fallback(dirfd, path, flags, mode);
}

#if defined(__aarch64__)
static const char kProcSelfFdPrefix[] = "/proc/self/fd/";
static const char kSyntheticRootPrefix[] = "/newroot";

/*
 * Aston's shared-kernel procfs exposes files opened below the cell root with
 * the synthetic /newroot prefix. Android's zygote deliberately validates and
 * later reopens inherited files by their canonical Android paths, so preserve
 * that security check by translating only this known namespace alias.
 *
 * Call readlinkat through the kernel rather than resolving the next readlink
 * symbol: this interposer is loaded before libc and must not recurse.
 */
ssize_t readlink(const char *path, char *buffer, size_t buffer_size) {
  ssize_t result = syscall(__NR_readlinkat, AT_FDCWD, path, buffer, buffer_size);
  if (result <= 0 || getenv(kCellMarker) == NULL ||
      strncmp(path, kProcSelfFdPrefix, sizeof(kProcSelfFdPrefix) - 1) != 0 ||
      (size_t)result <= sizeof(kSyntheticRootPrefix) - 1 ||
      memcmp(buffer, "/newroot/", sizeof(kSyntheticRootPrefix)) != 0) {
    return result;
  }

  const size_t prefix_length = sizeof(kSyntheticRootPrefix) - 1;
  memmove(buffer, buffer + prefix_length, (size_t)result - prefix_length);
  return result - (ssize_t)prefix_length;
}
#endif

static const char kSuAllowlistPath[] = "/dev/.droidloom-su-allow";
static const char kSuStagingXbin[] = "/dev/.droidloom-su/xbin";
static const char kSystemXbin[] = "/system/xbin";

static bool uid_in_su_allowlist(uid_t target_uid) {
  int fd = (int)syscall(__NR_openat, AT_FDCWD, kSuAllowlistPath,
                        O_RDONLY | O_CLOEXEC, 0);
  if (fd < 0) {
    return false;
  }

  char buf[4096];
  ssize_t n = syscall(__NR_read, fd, buf, sizeof(buf) - 1);
  (void)syscall(__NR_close, fd);
  if (n <= 0) {
    return false;
  }
  buf[n] = '\0';

  const char *p = buf;
  while (*p != '\0') {
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') {
      ++p;
    }
    if (*p == '\0') {
      break;
    }
    uid_t val = 0;
    bool any_digit = false;
    bool overflow = false;
    while (*p >= '0' && *p <= '9') {
      any_digit = true;
      uid_t digit = (uid_t)(*p - '0');
      if (val > (0xFFFFFFFFU - digit) / 10U) {
        overflow = true;
      } else {
        val = val * 10U + digit;
      }
      ++p;
    }
    if (any_digit && !overflow &&
        (*p == '\0' || *p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')) {
      if (val == target_uid) {
        return true;
      }
    } else {
      while (*p != '\0' && *p != '\n' && *p != '\r') {
        ++p;
      }
    }
  }
  return false;
}

static void maybe_mount_stealth_su(gid_t rgid, gid_t egid, gid_t sgid) {
  if (rgid < 10000 || rgid != egid || rgid != sgid) {
    return;
  }
  if ((uid_t)syscall(__NR_geteuid) != 0) {
    return;
  }
  if (!uid_in_su_allowlist((uid_t)rgid)) {
    return;
  }

  char self_ns[128];
  char init_ns[128];
  ssize_t self_len = syscall(__NR_readlinkat, AT_FDCWD, "/proc/self/ns/mnt",
                             self_ns, sizeof(self_ns));
  ssize_t init_len = syscall(__NR_readlinkat, AT_FDCWD, "/proc/1/ns/mnt",
                             init_ns, sizeof(init_ns));
  if (self_len <= 0 || init_len <= 0 ||
      (self_len == init_len && memcmp(self_ns, init_ns, (size_t)self_len) == 0)) {
    return;
  }

  // Isolate /system/xbin inside this child app's private mount namespace before
  // zygote installs the seccomp filter or drops privileges via setresuid.
  (void)syscall(__NR_mount, NULL, kSystemXbin, NULL, MS_PRIVATE, NULL);
  if (syscall(__NR_mount, kSuStagingXbin, kSystemXbin, NULL, MS_BIND, NULL) == 0) {
    // Directory mode 0755 root:root prevents unprivileged writes while omitting
    // MS_RDONLY lets authorized apps connect() to the AF_UNIX .sud socket inside.
    (void)syscall(__NR_mount, NULL, kSystemXbin, NULL,
                  MS_BIND | MS_REMOUNT | MS_NOSUID | MS_NODEV, NULL);
  }
}

int setresgid(gid_t rgid, gid_t egid, gid_t sgid) {
  int saved_errno = errno;
  maybe_mount_stealth_su(rgid, egid, sgid);
  errno = saved_errno;
  return (int)syscall(__NR_setresgid, rgid, egid, sgid);
}

static int copy_context(char **destination, const char *context,
                        bool return_length) {
  if (destination == NULL) {
    return -1;
  }
  *destination = strdup(context);
  if (*destination == NULL) {
    return -1;
  }
  return return_length ? (int)strlen(context) : 0;
}

int is_selinux_enabled(void) { return 0; }

int security_getenforce(void) { return 0; }

int security_setenforce(int value __attribute__((unused))) { return 0; }

int getcon(char **context) {
  return copy_context(context, kProcessContext, false);
}

int getprevcon(char **context) {
  return copy_context(context, kProcessContext, false);
}

int getpidcon(pid_t pid __attribute__((unused)), char **context) {
  return copy_context(context, kProcessContext, false);
}

int getpeercon(int fd __attribute__((unused)), char **context) {
  return copy_context(context, kProcessContext, false);
}

int getfilecon(const char *path __attribute__((unused)), char **context) {
  return copy_context(context, kFileContext, true);
}

int lgetfilecon(const char *path __attribute__((unused)), char **context) {
  return copy_context(context, kFileContext, true);
}

int fgetfilecon(int fd __attribute__((unused)), char **context) {
  return copy_context(context, kFileContext, true);
}

int security_compute_create(const char *source __attribute__((unused)),
                            const char *target __attribute__((unused)),
                            security_class_t object_class
                            __attribute__((unused)),
                            char **context) {
  // Android init rejects services when the computed context is identical to
  // its own even in permissive mode. The shared host kernel has no Android
  // policy to compute a transition, so return a distinct development-only
  // context while setexeccon remains a no-op. Host confinement is unchanged.
  return copy_context(context, kServiceContext, false);
}

int selinux_check_access(const char *source __attribute__((unused)),
                         const char *target __attribute__((unused)),
                         const char *object_class __attribute__((unused)),
                         const char *permission __attribute__((unused)),
                         void *audit_data __attribute__((unused))) {
  return 0;
}

#define DROIDLOOM_NOOP_CONTEXT(function_name)                                  \
  int function_name(const char *context __attribute__((unused))) { return 0; }

DROIDLOOM_NOOP_CONTEXT(setcon)
DROIDLOOM_NOOP_CONTEXT(setexeccon)
DROIDLOOM_NOOP_CONTEXT(setfscreatecon)
DROIDLOOM_NOOP_CONTEXT(setsockcreatecon)
DROIDLOOM_NOOP_CONTEXT(selinux_android_setcon)

#define DROIDLOOM_NOOP_PATH_CONTEXT(function_name)                             \
  int function_name(const char *path __attribute__((unused)),                  \
                    const char *context __attribute__((unused))) {             \
    return 0;                                                                  \
  }

DROIDLOOM_NOOP_PATH_CONTEXT(setfilecon)
DROIDLOOM_NOOP_PATH_CONTEXT(lsetfilecon)

int fsetfilecon(int fd __attribute__((unused)),
                const char *context __attribute__((unused))) {
  return 0;
}

int selinux_android_restorecon(const char *path __attribute__((unused)),
                               unsigned int flags __attribute__((unused))) {
  return 0;
}

int selinux_android_restorecon_pkgdir(const char *path __attribute__((unused)),
                                      const char *seinfo
                                      __attribute__((unused)),
                                      uid_t uid __attribute__((unused)),
                                      unsigned int flags
                                      __attribute__((unused))) {
  return 0;
}

void selinux_android_seapp_context_init(void) {}

int selinux_android_setcontext(uid_t uid __attribute__((unused)),
                               bool system_server __attribute__((unused)),
                               const char *seinfo __attribute__((unused)),
                               const char *name __attribute__((unused))) {
  return 0;
}

int selinux_status_open(int fallback __attribute__((unused))) { return 0; }

int selinux_status_updated(void) { return 0; }
