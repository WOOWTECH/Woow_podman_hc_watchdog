# Woow_podman_hc_watchdog

Keeps rootless podman's healthcheck timers working when the systemd user manager's private socket
is replaced.

當 systemd 使用者管理員的私有 socket 被換掉時，讓 rootless podman 的健康檢查計時器保持正常。

The first version is under review in a draft pull request.
