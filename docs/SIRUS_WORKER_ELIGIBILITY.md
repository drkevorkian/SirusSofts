# Local worker eligibility
The input router's `--gpu-only` flag is a hard eligibility policy; it excludes
CPU workers from chat and research even if a model is healthy there. The separate
`--gpu-percent` option remains a preference, not a substitute for this flag.
Fresh dual-AMD GPU-only installs set this flag; this change does not rewrite
existing OpenRC service configuration or restart any service.

For auto-routed interactive work, use the primary eligible AMD worker first.
A second AMD worker is for research by default. `--interactive-amd2` permits it
as a fallback only while the existing local enrollment marker is valid and the
configured model is available. NVIDIA and, when permitted, CPU are subsequent
choices. An explicit worker target is never silently rerouted. The router makes
at most one retry onto a different eligible worker, and stops if none is usable.
The optional Mac CPU research role is excluded by `--gpu-only`; deployments
that need this role should not use that global policy.

Upgrade the output gateway to accept the secondary AMD event label before
enabling interactive AMD2; otherwise the older event receiver rejects delivery.

Validate existing service flags and thermal headroom in a disposable environment
before any operator-approved rollout. Source tests use synthetic workers; they
do not establish model fit or GPU stability.
