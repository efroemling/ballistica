// Released under the MIT License. See LICENSE for details.

#if BA_PLATFORM_LINUX
#include "ballistica/base/app_platform/linux/app_platform_linux.h"

#include <spawn.h>
#include <sys/wait.h>

#include <cerrno>
#include <cstring>
#include <string>

#include "ballistica/base/base.h"
#include "ballistica/core/core.h"
#include "ballistica/core/logging/logging.h"

extern char** environ;  // NOLINT

namespace ballistica::base {

AppPlatformLinux::AppPlatformLinux() = default;

void AppPlatformLinux::DoOpenURL(const std::string& url) {
  // UPDATE - just relying on default Python webbrowser path now.
  // (technically could kill this override).
  AppPlatform::DoOpenURL(url);
}

/// Run 'xdg-open <path>' and wait for it; returns whether it succeeded.
///
/// Execs xdg-open directly (no shell), so nothing in the path needs
/// quoting. xdg-open hands the path to the desktop's handler and exits;
/// it fails when there's no desktop or no handler (or isn't installed).
static auto RunXdgOpen(const std::string& path) -> bool {
  // posix_spawnp's argv is char* const[]; the strings aren't modified.
  char arg0[] = "xdg-open";
  std::string arg1{path};
  char* argv[] = {arg0, arg1.data(), nullptr};

  pid_t pid{};
  int err = posix_spawnp(&pid, "xdg-open", nullptr, nullptr, argv, environ);
  if (err != 0) {
    g_core->logging->Log(
        LogName::kBa, LogLevel::kWarning,
        "Unable to run xdg-open for '" + path + "': " + strerror(err));
    return false;
  }

  int status{};
  pid_t r;
  do {
    r = waitpid(pid, &status, 0);
  } while (r == -1 && errno == EINTR);
  if (r == -1) {
    // Can't learn the result (e.g. someone set SIGCHLD to SIG_IGN, so the
    // child was reaped for us). It may well have worked; don't pile a
    // fallback on top of a window that probably opened.
    g_core->logging->Log(
        LogName::kBa, LogLevel::kWarning,
        "Unable to get xdg-open result for '" + path + "': " + strerror(errno));
    return true;
  }
  if (WIFEXITED(status) && WEXITSTATUS(status) == 0) {
    return true;
  }
  g_core->logging->Log(
      LogName::kBa, LogLevel::kWarning,
      "xdg-open failed for '" + path + "' ("
          + (WIFEXITED(status)
                 ? "exit code " + std::to_string(WEXITSTATUS(status))
                 : "status " + std::to_string(status))
          + ").");
  return false;
}

auto AppPlatformLinux::SupportsOpenDirExternally() -> bool { return true; }

void AppPlatformLinux::OpenDirExternally(const std::string& path) {
  // With no desktop to show it in (or no handler), at least tell the
  // user where it is.
  if (!RunXdgOpen(path)) {
    g_base->ScreenMessage(path, {1.0f, 1.0f, 1.0f}, true);
  }
}

void AppPlatformLinux::OpenFileExternally(const std::string& path) {
  if (!RunXdgOpen(path)) {
    g_base->ScreenMessage(path, {1.0f, 1.0f, 1.0f}, true);
  }
}

}  // namespace ballistica::base

#endif  // BA_PLATFORM_LINUX
