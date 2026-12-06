# Pinned local Vulkan inference build

This helper is for the local Ubuntu desktop, not the public VPS. It does not
install a model or start a service.

1. Review a full 40-character lowercase commit SHA in the upstream
   `ggml-org/llama.cpp` repository. Make sure that revision supports the
   Vulkan devices and benchmark options you intend to use. No revision is
   selected for you. Install Git from Ubuntu's repositories first if absent.
2. As the desktop user, run:

   ```bash
   bash deploy/ubuntu-desktop/install-vulkan-inference.sh --install FULL_LLAMA_CPP_SHA
   ```

   On a fresh install the helper fetches exactly the approved commit from the
   upstream repository and checks it out detached. If an existing checkout has
   a different origin, revision or local content, it is left untouched and the
   build stops before invoking sudo. If you intend to change revisions, first
   review and back up the old checkout and build outside the installer, then
   rerun with the new approved SHA.
3. After a successful build and device-list check, the helper records the
   source commit as `~/.local/share/sirus-vulkan/source-commit.txt`. This
   identifies source, not a signed release or a reproducible-binary assertion.
   For comparisons, record the executable hash, model hash, build flags and
   driver versions separately.

Run the offline installer tests without downloading llama.cpp or invoking
sudo or CMake:

```bash
python3 -B -m unittest discover -s deploy/tests -p 'test_vulkan_source_pin.py' -v
```
