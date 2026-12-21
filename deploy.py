#!/usr/bin/env python3
"""Pull and deploy only a successful build of the approved Hermes production ref."""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
REPO = "frenkbit/hermes-agent"
REGISTRY = "ghcr.io/frenkbit/hermes-agent"
NAME = "hermes-agent"
DATA = Path("/opt/hermes-agent/data")
GIB = 1024 ** 3
MIN_NEW_IMAGE = 7 * GIB
MIN_CACHED_IMAGE = 2 * GIB

def run(args, *, capture=False, env=None, check=True):
    return subprocess.run(args, text=True, capture_output=capture, env=env, check=check)

def value(args):
    return run(args, capture=True).stdout.strip()

def api_json(endpoint):
    return json.loads(value(["gh", "api", endpoint]))

def container_exists(name):
    return run(["docker", "container", "inspect", name, "--format", "{{.Id}}"], capture=True, check=False).returncode == 0

def image_exists(ref):
    return run(["docker", "image", "inspect", ref, "--format", "{{.Id}}"], capture=True, check=False).returncode == 0

def compose(image, *args):
    env = dict(os.environ, HERMES_IMAGE=image, HERMES_DATA_DIR=str(DATA))
    return run(["docker", "compose", "-f", str(ROOT / "docker-compose.yml"), *args], env=env)

def successful_digest(run_id, lock):
    job = api_json(f"repos/{REPO}/actions/runs/{run_id}")
    if job["head_branch"] != "deployment" or job["path"].split("@")[0] != ".github/workflows/build-hermes.yml":
        raise RuntimeError("Not the authorized Hermes build workflow")
    if job["status"] != "completed" or job["conclusion"] != "success":
        raise RuntimeError(f"GitHub build {run_id}: {job['status']} / {job.get('conclusion') or 'not yet complete'}")
    built_lock = json.loads(value(["gh", "api", "-H", "Accept: application/vnd.github.raw+json",
        f"repos/{REPO}/contents/release.json?ref={job['head_sha']}"]))
    if built_lock != lock:
        raise RuntimeError("Build release lock differs from the locally approved lock")
    # The tag-specific final line is emitted by docker push only after publication.
    log = value(["gh", "run", "view", str(run_id), "-R", REPO, "--log"])
    pattern = rf"\bsha-{re.escape(lock['commit'])}: digest: (sha256:[0-9a-f]{{64}})\b"
    digests = set(re.findall(pattern, log))
    if len(digests) != 1:
        raise RuntimeError("Cannot identify a unique published digest from successful build logs")
    return f"{REGISTRY}@{digests.pop()}"

def persist_pin(image):
    # Compose's local .env contains only deployment overrides, not Hermes credentials.
    target = ROOT / ".env"
    lines = target.read_text().splitlines() if target.exists() else []
    lines = [line for line in lines if not line.startswith(("HERMES_IMAGE=", "HERMES_DATA_DIR="))]
    lines.extend((f"HERMES_IMAGE={image}", f"HERMES_DATA_DIR={DATA}"))
    temporary = ROOT / ".env.rollout-tmp"
    temporary.write_text("\n".join(lines) + "\n")
    temporary.chmod(0o600)
    temporary.replace(target)
    (ROOT / "deployed-image.txt").write_text(image + "\n")

def verify_running(lock):
    for _ in range(24):
        try:
            stamp = json.loads(value(["docker", "exec", "--user", "hermes", NAME, "cat", "/opt/hermes/install-stamp.json"]))
            if stamp["commit"] != lock["commit"] or stamp["baseVersion"] != lock["version"]:
                raise RuntimeError("Running container has unexpected commit/version")
            if value(["docker", "exec", "--user", "hermes", NAME, "id", "-u"]) == "0":
                raise RuntimeError("Hermes is running as root")
            if value(["docker", "inspect", NAME, "--format", "{{.State.Status}}"]) == "running":
                return
        except subprocess.CalledProcessError:
            pass
        time.sleep(5)
    raise RuntimeError("New container did not become ready")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int, required=True, help="GitHub Actions build run ID")
    parser.add_argument("--apply", action="store_true", help="Explicitly apply the validated image; otherwise only check")
    args = parser.parse_args()
    lock = json.loads((ROOT / "release.json").read_text())
    if not re.fullmatch(r"[a-f0-9]{40}", lock["commit"]) or lock["platform"] != "linux/amd64":
        raise RuntimeError("Invalid local release lock")
    if api_json(f"repos/{REPO}/branches/production")["commit"]["sha"] != lock["commit"]:
        raise RuntimeError("Production differs from local release lock")
    if not DATA.is_dir():
        raise RuntimeError("Existing Hermes data directory is missing")
    docker_root = Path(value(["docker", "info", "--format", "{{.DockerRootDir}}"]))
    free = shutil.disk_usage(docker_root).free
    print(f"Docker disk free: {free / GIB:.2f} GiB", flush=True)
    ref = successful_digest(args.run_id, lock)
    print(f"Verified published image: {ref}", flush=True)
    required = MIN_CACHED_IMAGE if image_exists(ref) else MIN_NEW_IMAGE
    if free < required:
        raise RuntimeError(f"Insufficient space to preserve rollback image: require {required/GIB:.0f} GiB")
    compose(ref, "config", "--quiet")
    if not args.apply:
        print("CHECK PASSED; no container or data changed.")
        return
    if os.geteuid() != 0:
        raise RuntimeError("Apply requires an authorized root session")
    os.umask(0o077)
    with (ROOT / ".rollout.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(["docker", "pull", ref])
        if shutil.disk_usage(docker_root).free < MIN_CACHED_IMAGE:
            raise RuntimeError("Too little free space after pull; existing container left untouched")
        run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "python", ref,
             "-c", 'import json,sys; p=json.load(open("/opt/hermes/install-stamp.json"));assert p["commit"]==sys.argv[1] and p["baseVersion"]==sys.argv[2]', lock["commit"], lock["version"]])
        old_image = value(["docker", "inspect", NAME, "--format", "{{.Config.Image}}"])
        if old_image == ref and value(["docker", "inspect", NAME, "--format", "{{.State.Status}}"]) == "running":
            verify_running(lock)
            persist_pin(ref)
            print("Already deployed; no restart needed.")
            return
        project = value(["docker", "inspect", NAME, "--format", '{{index .Config.Labels "com.docker.compose.project"}}'])
        initial = not project or project == "<no value>"
        if not initial and project != NAME:
            raise RuntimeError("Container belongs to a different Compose project")
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        rollback = f"{NAME}-rollback-{stamp}"
        backups = ROOT / "backups"
        backups.mkdir(mode=0o700, exist_ok=True)
        backup = backups / f"data-{stamp}.tar.gz"
        stopped = False
        moved = False
        try:
            run(["docker", "stop", NAME])
            stopped = True
            run(["tar", "--numeric-owner", "-czf", str(backup), "-C", str(DATA.parent), DATA.name])
            if initial:
                run(["docker", "rename", NAME, rollback])
                moved = True
            compose(ref, "up", "-d", "--no-build", "--pull", "never")
            verify_running(lock)
            persist_pin(ref)
            print(f"DEPLOYED {ref}; local private backup: {backup}")
            if moved:
                print(f"Previous container preserved, stopped: {rollback}")
        except Exception:
            if stopped:
                if initial:
                    if moved:
                        compose(ref, "down")  # only this deployment project; never remove volumes
                        if container_exists(rollback):
                            run(["docker", "rename", rollback, NAME])
                    run(["docker", "start", NAME])
                else:
                    compose(old_image, "up", "-d", "--no-build", "--pull", "never")
                print(f"Previous image restarted. The pre-deploy data backup remains at {backup}; inspect before restoring data.")
            raise

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ROLLOUT BLOCKED: {exc}", file=sys.stderr)
        sys.exit(1)
