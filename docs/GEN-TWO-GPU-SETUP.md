# Gen Two GPU setup

Use this on Gentoo with the GTX 1060 3 GB and the AMD Polaris card. Run each stage separately; check the result before continuing. Package changes are only made by the explicitly invoked `drivers` stage.

1. `bash gpu-setup.sh plan` confirms the selected source tree matches the running hardened kernel and previews NVIDIA 580.196.07 plus the exact installed Mesa package. No installation. If NVIDIA is already installed and verified, the plan includes only Mesa.
2. `sudo bash gpu-setup.sh drivers` shows Portage's confirmation. It installs the supported proprietary NVIDIA module and reinstalls Mesa in place. It does not uninstall amdgpu, run depclean, change SDDM, or restart anything. Stop if Portage fails or the module check fails.
3. Read Portage's package messages before restarting. The script does not automatically change Nouveau blacklists, regenerate initramfs, or reboot. Once you have rebooted by choice, run `bash gpu-setup.sh verify` from your own session. Only retry Plasma Wayland after it verifies the 1060 is bound to NVIDIA and NVIDIA DRM modesetting is on. If Wayland still fails, return to Plasma X11. Keep the existing working login configuration available.
4. `bash gpu-setup.sh amd-test /absolute/path/to/llama-cli /absolute/path/to/local.gguf` runs as your normal user. It refuses to start with a local llama process already running and will only select one recognized AMD Polaris Vulkan device. Type `AMD` to start four offloaded layers with a small prompt. This can still trigger the known fault; a pass is not a sustained load qualification. No remote requests, service changes or changes to Jarvis routing.

If the NVIDIA driver does not bind after restart, do not assume Nouveau can simply be removed. Compare the reported module, boot configuration and distribution package messages before changing the initramfs. This published workflow was tested with isolated synthetic fixtures, not on the target GPUs.
