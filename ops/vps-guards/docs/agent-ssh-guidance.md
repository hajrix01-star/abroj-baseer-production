# Remote scripts

Always wrap remote heredocs and set a deadline:

```sh
ssh -o ServerAliveInterval=30 root@host 'run-remote-guarded --timeout 120 --stdin-python' <<'PY'
print('bounded work')
PY
```

Never leave a `while True` or polling loop without both a sleep and an overall deadline. Do not start background or nohup processes unless explicitly declared and managed. Keep scripts free of secrets in logs. Set SSH keepalives, and close Paramiko channels even on timeout:

```python
channel = None
try:
    stdin, stdout, stderr = client.exec_command(
        'run-remote-guarded --timeout 120 --stdin-python',
        timeout=140, get_pty=False)
    channel = stdout.channel
    stdin.write("print('bounded work')\n")
    stdin.channel.shutdown_write()
    # Drain both streams concurrently if output can exceed the SSH window.
    print(stdout.read().decode())
    print(stderr.read().decode())
    status = channel.recv_exit_status()
finally:
    if channel is not None:
        channel.close()
```

Use `client.get_transport().set_keepalive(30)` for Paramiko. A disconnect alone may not immediately deliver a signal on every SSH/server configuration; the wrapper deadline remains the backstop. Commands that deliberately create a new session can escape its process group and must not be used with this wrapper.
