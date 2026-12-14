#!/usr/bin/env python3
"""Compose pinned, locally available Sirus changes and run fixed offline tests."""
from argparse import ArgumentParser
from dataclasses import dataclass
import os
from pathlib import Path
import pwd
import re
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4


FULL_OID = {"sha1": re.compile(r"[0-9a-f]{40}\Z"),
            "sha256": re.compile(r"[0-9a-f]{64}\Z")}
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
CID = re.compile(r"[0-9a-f]{64}\Z")
MAX_TIPS = 32
GIT_SECONDS = 120

PYTHON_SUITE = """
python3 -B -m unittest discover -s sirus-ai-dual-tunnel/tests -v
python3 -B -m unittest discover -s gentoo-node/tests -p test_pdf_duplicate_audit.py -v
bash -n sirus-ai-dual-tunnel/gentoo/install.sh
bash -n sirus-ai-dual-tunnel/gentoo/upgrade-in-place.sh
bash -n sirus-ai-dual-tunnel/ubuntu/upgrade-in-place.sh
node --check sirus-ai-dual-tunnel/ubuntu/web/app.js
node sirus-ai-dual-tunnel/tests/test_math_render.js
"""
CMS_SUITE = """
php CMS/tests/access_control_test.php
php CMS/tests/ai_manual_view_test.php
php CMS/tests/ai_research_test.php
php CMS/tests/ai_continuous_test.php
php CMS/tests/ai_procedures_test.php
php CMS/tests/ai_evidence_test.php
php CMS/tests/node_registry_test.php
php CMS/tests/smoke.php
"""
PROFILES = {"sirus": PYTHON_SUITE, "cms": CMS_SUITE, "all": PYTHON_SUITE + CMS_SUITE}


class ValidationError(Exception):
    """Input, composition, or isolated test validation failed."""


@dataclass(frozen=True)
class Composition:
    tree: str
    checkout: Path


def git_env():
    # Fresh HOME/config, no agent socket, proxies, remotes, or lazy fetches.
    return {
        "PATH": os.defpath, "HOME": "/nonexistent", "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1",
    }


def git(where, *args, stdin=None, stdout=subprocess.PIPE, check=True):
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
         "-C", str(where), *args],
        env=git_env(), stdin=stdin if stdin is not None else subprocess.DEVNULL,
        stdout=stdout, stderr=subprocess.PIPE, timeout=GIT_SECONDS, check=check, umask=0o022,
    )


def prepare(repo, workspace, base, tips):
    """Read the caller's Git objects, never its worktree contents."""
    repo = Path(repo).resolve(strict=True)
    refs = [base, *tips]
    if len(tips) > MAX_TIPS or len(refs) != len(set(refs)):
        raise ValidationError("duplicate pins or too many draft tips")
    fmt = git(repo, "rev-parse", "--show-object-format").stdout.decode("ascii").strip()
    pattern = FULL_OID.get(fmt)
    if pattern is None or any(not pattern.fullmatch(oid) for oid in refs):
        raise ValidationError("base and tips must be full, lowercase commit object IDs")
    obj_path = git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    objects = Path(os.fsdecode(obj_path.stdout.rstrip(b"\n"))).resolve(strict=True)
    if not objects.is_dir() or "\n" in str(objects) or "\r" in str(objects):
        raise ValidationError("unsupported local object directory")

    scratch = workspace / "composition"
    scratch.mkdir()
    git(scratch, "init", "--quiet", "--template=", "--object-format=" + fmt)
    (scratch / ".git" / "objects" / "info" / "alternates").write_bytes(
        os.fsencode(objects) + b"\n"
    )
    for oid in refs:
        resolved = git(scratch, "rev-parse", "--verify", oid + "^{commit}", check=False)
        if resolved.returncode or resolved.stdout.decode("ascii").strip() != oid:
            raise ValidationError(f"commit pin missing or not an exact commit: {oid}")
    for tip in tips:
        ancestry = git(scratch, "merge-base", "--is-ancestor", base, tip, check=False)
        if ancestry.returncode:
            raise ValidationError(f"draft tip does not descend from the pinned common base: {tip}")
    git(scratch, "read-tree", "--reset", "-u", base)

    # Stage only the changes in each base-to-tip snapshot. No commits, refs,
    # cherry-picks, merge operation, remote lookup or mutation of the source.
    for tip in tips:
        patch = workspace / "draft.patch"
        with patch.open("wb") as output:
            git(scratch, "diff", "--binary", "--no-ext-diff", "--no-textconv",
                base, tip, "--", stdout=output)
        if patch.stat().st_size:
            with patch.open("rb") as changes:
                applied = git(scratch, "apply", "--index", "--3way", "--whitespace=nowarn",
                              stdin=changes, check=False)
            if applied.returncode:
                raise ValidationError(f"draft patch could not be applied cleanly: {tip}; "
                                      "no tests ran")
    tree = git(scratch, "write-tree").stdout.decode("ascii").strip()
    checkout = workspace / "test-tree"
    checkout.mkdir(mode=0o755)
    checkout.chmod(0o755)
    git(scratch, "checkout-index", "--all", "--prefix=" + str(checkout) + "/")
    return Composition(tree=tree, checkout=checkout)


def engine_env():
    # The local engine may need its standard storage/runtime dirs. Nothing
    # from the caller's environment is passed into the test container.
    uid = os.getuid()
    env = {"PATH": os.defpath, "HOME": pwd.getpwuid(uid).pw_dir, "LC_ALL": "C"}
    run_dir = f"/run/user/{uid}"
    if Path(run_dir).is_dir():
        env["XDG_RUNTIME_DIR"] = run_dir
    return env


def engine_prefix(engine, workspace):
    if engine == "podman":
        return ["podman", "--remote=false"]
    directory = workspace / "docker-config"
    directory.mkdir(exist_ok=True)
    # Ignore caller Docker context, user proxy entries and registry credentials.
    return ["docker", "--host", "unix:///var/run/docker.sock", "--config", str(directory)]


def test_command(prefix, workspace, checkout, image, profile):
    if not IMAGE_ID.fullmatch(image):
        raise ValidationError("use a locally present image ID: sha256:<64 lowercase hex>")
    if profile not in PROFILES:
        raise ValidationError("unknown test profile")
    flags = [
        "run", "--rm", "--pull=never", "--network=none", "--read-only",
        "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--user=65534:65534", "--pids-limit=160", "--memory=2g", "--cpus=2",
        "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=512m,mode=1777",
        "--mount", f"type=bind,source={checkout},target=/src,readonly",
        "--workdir", "/src", "--env", "HOME=/tmp", "--env", "TMPDIR=/tmp",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--name", "sirus-draft-check-" + uuid4().hex,
        "--cidfile", str(workspace / "test-container.cid"),
        "--entrypoint", "/bin/sh",
    ]
    image_ref = image
    if prefix[0] == "podman":
        hooks = workspace / "empty-oci-hooks"
        hooks.mkdir(exist_ok=True)
        flags.extend(["--http-proxy=false", "--env-host=false", "--hooks-dir", str(hooks)])
        image_ref = image.removeprefix("sha256:")
    # Non-interactive and fixed: no user/draft-chosen shell command or install.
    return [*prefix, *flags, image_ref, "-ceu", PROFILES[profile]]


def run_tests(engine, workspace, composition, image, profile, timeout):
    prefix = engine_prefix(engine, workspace)
    command = test_command(prefix, workspace, composition.checkout, image, profile)
    env = engine_env()
    cidfile = workspace / "test-container.cid"
    try:
        image_ref = image.removeprefix("sha256:") if engine == "podman" else image
        inspected = subprocess.run([*prefix, "image", "inspect", "--format", "{{.Id}}", image_ref],
                                   env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, timeout=15, check=False)
        if (inspected.returncode or inspected.stdout.decode("ascii").strip().removeprefix("sha256:")
                != image.removeprefix("sha256:")):
            raise ValidationError("exact pinned test image is not available locally; no pull attempted")
        result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, timeout=timeout)
        if result.returncode:
            raise ValidationError(f"isolated test profile failed (exit {result.returncode})")
    finally:
        if cidfile.is_file():
            cid = cidfile.read_text(encoding="ascii").strip()
            if CID.fullmatch(cid):
                subprocess.run([*prefix, "rm", "-f", cid], env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=15, check=False)


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="local repo with all pinned commits")
    parser.add_argument("--base", required=True, help="full common-base commit object ID")
    parser.add_argument("--tip", action="append", default=[], help="full draft commit, in apply order; repeatable")
    parser.add_argument("--engine", choices=("podman", "docker"), default="podman")
    parser.add_argument("--image", help="preloaded image ID (sha256:...)")
    parser.add_argument("--profile", choices=PROFILES, default="all")
    parser.add_argument("--timeout", type=int, default=900, help="isolated test timeout in seconds")
    parser.add_argument("--compose-only", action="store_true", help="verify pins and compose; execute no draft code")
    args = parser.parse_args(argv)
    if args.compose_only == bool(args.image):
        parser.error("choose exactly one of --compose-only and --image")
    if args.image and not IMAGE_ID.fullmatch(args.image):
        parser.error("--image must be a full local sha256 image ID")
    if not 1 <= args.timeout <= 1800:
        parser.error("--timeout must be between 1 and 1800 seconds")
    try:
        with TemporaryDirectory(prefix="sirus-draft-check-", dir="/tmp") as directory:
            workspace = Path(directory)
            result = prepare(args.repo, workspace, args.base, args.tip)
            print(f"base={args.base} composed_tree={result.tree} drafts={len(args.tip)}", flush=True)
            if args.compose_only:
                print("Composition passed. No draft tests ran.")
            else:
                run_tests(args.engine, workspace, result, args.image, args.profile, args.timeout)
                print(f"Offline test profile passed: {args.profile}")
    except subprocess.CalledProcessError as exc:
        print(f"Validation failed: Git preparation exited {exc.returncode}.", flush=True)
        return 1
    except (ValidationError, OSError, UnicodeError, subprocess.TimeoutExpired) as exc:
        # Keep subprocess stderr/context and caller environment out of summaries.
        message = str(exc) if isinstance(exc, ValidationError) else type(exc).__name__
        print(f"Validation failed: {message}", flush=True)
        return 1
    except KeyboardInterrupt:
        print("Canceled. No changes applied to the source repository.", flush=True)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
