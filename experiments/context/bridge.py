"""Exchange an isolated local browser verdict for a remote benchmark patch."""

from hashlib import sha256
from pathlib import Path
import re
import subprocess
import tempfile
import time
from uuid import uuid4


PATCH_LIMIT = 64 * 1024
REQUEST = re.compile(r"BROWSER_REQUEST ([0-9a-f]{32}) ([0-9a-f]{64})")
REMOTE_PATH = re.compile(r"/tmp/pi-qwen-context-[0-9a-f]{32}")
TUNNEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
VERDICT_TIMEOUT = 26
TRANSFER_TIMEOUT = 6
EXPECTED_CHECKS = {
    "status_facet_before_period", "reset_filters_preserves_selection",
    "history_and_task_links", "fragment_reveals_filtered_run",
    "direct_task_fragment", "unknown_fragment_keeps_default", "empty_history",
}


def request_check(stdout, directory):
    """Publish a sandbox-produced patch and wait for the matching verdict."""
    payload = stdout.encode("utf-8")
    if not payload or len(payload) > PATCH_LIMIT:
        return False
    digest = sha256(payload).hexdigest()
    key = uuid4().hex
    request = directory / f"check-{key}.json"
    verdict = directory / f"verdict-{key}"
    try:
        with request.open("xb") as stream:
            stream.write(payload)
        print("BROWSER_REQUEST", key, digest, flush=True)
        deadline = time.monotonic() + VERDICT_TIMEOUT
        while time.monotonic() < deadline:
            if verdict.is_file():
                return verdict.read_text(encoding="ascii") == digest
            time.sleep(0.1)
        return False
    except (OSError, UnicodeError):
        return False
    finally:
        request.unlink(missing_ok=True)
        verdict.unlink(missing_ok=True)


def respond_to_check(line, tunnel, remote_path, seed, *, verify=None):
    """Verify received bytes in local Chromium and return a digest-bound verdict."""
    match = REQUEST.fullmatch(line)
    if not match or not TUNNEL.fullmatch(tunnel) or not REMOTE_PATH.fullmatch(remote_path):
        return False
    key, digest = match.groups()
    verdict = "no"
    try:
        if verify is None:
            from browser_workload import verify_patches
            verify = verify_patches
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / "patch.json"
            subprocess.run(
                ["vsterm", "cp", f"{tunnel}:{remote_path}/check-{key}.json", str(dest)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=TRANSFER_TIMEOUT,
            )
            with dest.open("rb") as stream:
                payload = stream.read(PATCH_LIMIT + 1)
            if len(payload) <= PATCH_LIMIT and sha256(payload).hexdigest() == digest:
                results = verify(payload.decode("utf-8"), seed)
                if (len(results) == len(EXPECTED_CHECKS)
                        and {check["name"] for check in results} == EXPECTED_CHECKS
                        and all(check["passed"] is True for check in results)):
                    verdict = digest
    except Exception as error:
        print("Browser readiness check unavailable", type(error).__name__, flush=True)
    target = f"{remote_path}/verdict-{key}"
    try:
        subprocess.run(
            ["vsterm", "run", tunnel, "--",
             f"umask 077 && printf %s {verdict} > {target}.tmp && mv {target}.tmp {target}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=TRANSFER_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        print("Browser readiness verdict unavailable", flush=True)
        return False
    return verdict == digest
