# Offline composition and validation for Sirus drafts

Run this helper from a trusted checkout of the public Sirus repository. It
combines explicit candidate commit IDs into a disposable checkout and can run the
fixed Sirus and CMS test profiles in an offline container. It does not fetch,
commit, merge, push, touch live systems, or mark a result approved.

## 1. Pin the candidate

Use the reviewed 40-character base and the exact reviewed tip of each draft.
Supply tips in the intended application order. All pins must already be present
as commits in the local object store and all tips must descend from the supplied
base. A branch or tag name, an abbreviated pin, a missing object, or a conflict
stops the run. Inspecting or fetching candidate IDs is a separate operator step.

For stacked drafts, supply the leaf tip only if it already contains the earlier
drafts. For example, the reviewed-specification receipt and lookup stack should
be represented by the final lookup tip, not individual cumulative patches for
all three drafts. Keep unrelated drafts as separate tip arguments. The runner
never guesses ordering or resolves a conflict.

    python3 scripts/validate_pinned_drafts.py --repo . \
      --base "$BASE_SHA" --tip "$FIRST_TIP_SHA" --tip "$SECOND_TIP_SHA" \
      --compose-only

The result identifies the composed Git tree ID for review. It is not a commit
or a release. No draft code runs in compose-only mode. The disposable checkout
is always discarded; the caller's working files, index and refs are untouched.

## 2. Run the offline profiles

Use Linux, a local Podman or Docker daemon, and a trusted, previously loaded
image with a full local sha256 image ID. The image must contain Python 3 with
SQLite/FTS5, Bash, Node.js and, for CMS tests, PHP CLI with PDO SQLite and Sodium.
No image is selected or downloaded automatically. Review the image contents
before use; do not bake secrets into it.

    python3 scripts/validate_pinned_drafts.py --repo . \
      --base "$BASE_SHA" --tip "$FIRST_TIP_SHA" --tip "$SECOND_TIP_SHA" \
      --engine podman --image "$APPROVED_LOCAL_IMAGE_ID" --profile all

Use one profile per run:

- **sirus**: public dual-tunnel Python suite, PDF duplicate regression, selected
  shell syntax and frontend rendering.
- **cms**: public CMS access, manuals, research, node registry and smoke tests.
- **all**: both profiles.

The container runs without network access, as a non-root UID, with a read-only
root and source tree, a temporary scratch filesystem, and process/CPU/memory
limits. The runner passes no caller environment to test code and does not mount
the caller's home, Git objects, service sockets or credentials. Docker uses its
local Unix socket from outside the container and an empty client configuration;
Podman uses local mode with host environment and proxy injection disabled.
If the runner cannot establish those constraints, it fails rather than running
the tests directly on the host.

These are local draft-composition results, not full GitHub CI, a security
certification, a production validation, or deployment permission. Keep
detailed test output private when it contains implementation details. An exact
pin is a reproducibility check, not a reason to run unreviewed code.

## Verify the helper itself

    python3 -B -m unittest discover -s scripts/tests -p test_validate_pinned_drafts.py -v

The runner tests use temporary synthetic repositories and do not require a
container runtime or a network.
