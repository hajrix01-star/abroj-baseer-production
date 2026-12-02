# VPS CPU guards

These optional tools bound remote commands and alert on sustained CPU pressure. Merging these files installs and enables nothing. Review and approve the following commands before using them on a host. The tools make no HTTP requests or SQL queries.

`bin/run-remote-guarded` executes a command in its own session, with timeout, reduced CPU priority and best-effort I/O priority. It logs only caller address, PID, duration and status. See [agent guidance](docs/agent-ssh-guidance.md) for SSH usage and limitations. `bin/runaway-watchdog` samples processes once per minute; `bin/cpu-early-alert` samples host CPU for 25 seconds every two minutes. Their timers, configuration examples and local tests are in `systemd/`, `config/` and `tests/`.

The watchdog alerts after CPU exceeds 50% of one core continuously for 15 minutes (10 minutes for a qualifying orphan). Process identity includes start time; gaps longer than two minutes reset the run. A qualifying orphan has PPID 1, a listed interpreter name, and a session scope in its current cgroup. Cgroups do not preserve reliable parent history, so an orphan moved out of its SSH session will not be classified as such. The default exact-name allowlist is `odoo,postgres`; extend `ALLOWLIST` with comma-separated comm names as required. Alerts are limited to one per process per hour. `AUTO_KILL_ORPHANS=0` is the default. Setting it to `1` opts into SIGTERM and, after 15 seconds, SIGKILL for a root session-scope orphan only after all strict command, I/O, descriptor, CPU and duration checks pass. Inaccessible data prevents termination. The service runs as root because reading other users' process I/O and descriptors, and the optional termination, require it. Process and descriptor checks cannot be atomic; enable termination only after separate operational review.

CPU alerts use 15-minute load per online CPU, 25-second steal and I/O wait samples, rolling steal samples, and CPU PSI some avg300. WARN: load ratio >= 1.5 sustained 15 minutes, 10-minute sampled steal >= 20%, or PSI >= 60. CRIT: load ratio >= 3 or 5-minute sampled steal >= 40%. Missing timer intervals break a rolling window. Sampling gives an estimate, not a continuous measurement. Alerts are limited to one per level per 30 minutes, with recovery when all conditions clear. The top five processes include comm, PID, user, CPU and elapsed time, never command arguments. Both tools append JSON lines under `/var/log/` and use syslog. Configure log rotation locally. The optional `ALERT_HOOK` is an executable absolute path invoked with one JSON message argument; it must not require shell expansion. Hook failures are ignored. Configuration is simple `KEY=value` text, not shell code. `SAMPLE_SECONDS` defaults to 25 and is clamped to 20–30 seconds.

Run the following from this directory as root **only after approval**:

```sh
# 1. Install executables and units.
install -m 0755 bin/run-remote-guarded bin/runaway-watchdog bin/cpu-early-alert /usr/local/sbin/
install -m 0644 systemd/runaway-watchdog.service systemd/runaway-watchdog.timer systemd/cpu-early-alert.service systemd/cpu-early-alert.timer /etc/systemd/system/
# 2. Create persistent state and install defaults only if absent.
install -d -m 0750 /var/lib/runaway-watchdog /var/lib/cpu-early-alert
[ -e /etc/runaway-watchdog.conf ] || install -m 0644 config/runaway-watchdog.conf /etc/runaway-watchdog.conf
[ -e /etc/cpu-early-alert.conf ] || install -m 0644 config/cpu-early-alert.conf /etc/cpu-early-alert.conf
# 3. Enable the timers.
systemctl daemon-reload
systemctl enable --now runaway-watchdog.timer cpu-early-alert.timer
# 4. Verify.
systemctl list-timers runaway-watchdog.timer cpu-early-alert.timer
systemctl status runaway-watchdog.timer cpu-early-alert.timer
/usr/local/sbin/runaway-watchdog --once --dry-run
/usr/local/sbin/cpu-early-alert --dry-run
# 5. Disable both timers to uninstall the scheduled jobs.
systemctl disable --now runaway-watchdog.timer cpu-early-alert.timer
```

Disabling timers leaves installed files, configuration, logs and state for review. `--dry-run` prints alerts and does not persist state, invoke hooks, log, or signal processes; repeated dry runs alone cannot build history. For local fixture tests run `python3 -m unittest discover -s ops/vps-guards/tests -v` and `bash ops/vps-guards/tests/test-wrapper.sh` from the worktree root. Both monitors accept `--proc-root` and `--state-dir` for fixture testing; the watchdog also accepts `--once` (the default is one sample per invocation).
