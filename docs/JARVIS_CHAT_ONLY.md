# Jarvis interactive chat without background research

The input server's `--chat-only` option leaves the interactive chat queue
and output delivery running. It does not start its PDF/web research, continuous
research, inventory or manual-index synchronization workers. It refuses new
research submissions without reading or enqueuing them. Existing approved
manual context can still be used by interactive chat. The option does not
delete, unpause, or drain either research queue.

This option does not stop system services outside the input process. Before
enabling interactive inference after overheating, check that PDF ingest,
automatic research schedules and any other direct model clients remain off.
Do not start a second GPU worker, change thermal settings, or run a benchmark
as part of this verification.

On the installed host, while input and compute are stopped, identify the actual
input script and existing OpenRC arguments. Stage the reviewed source and
preserve the current executable and config. Verify that the staged entry point
advertises `--chat-only`. Apply that option to the existing launcher without
removing GPU-only, port, queue or policy settings. After operator-approved
startup, check the loopback input health response for `"chat_only": true`
before making the chat request. If the value is missing/false, stop input and
inspect the launcher; do not fall back to a normal startup. Confirm the GPU is
stable before submitting one small interactive request. A separate authenticated
knowledge relay is unaffected and still requires its own verification.
