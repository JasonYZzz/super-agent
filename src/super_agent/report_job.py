"""Detached supervisor for one approved report operation. The receipt survives API restarts."""

import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False))
    temp.replace(path)


def supervise(folder):
    with (folder / "supervisor.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if (folder / "started.json").exists() or (folder / "exit.json").exists():
            return
        job = json.loads((folder / "job.json").read_text())
        write_json(folder / "started.json", {"time": time.time()})
        cmd = [job["python"], "-B", job["script"]]
        if job["phase"] == "ppt":
            cmd += [
                "--evidence",
                job["evidence"],
                "--output",
                str(folder / "output/report/presentation.pptx"),
            ]
            cmd += ["--full-text"] if job["mode"] == "full_text" else ["--outline", job["outline"]]
        else:
            cmd += [
                "--source",
                job["source"],
                "--domain",
                job["domain"],
                "--output-dir",
                str(folder / "output"),
            ]
            cmd += ["--check"] if job["phase"] == "check" else ["--remote-consent"]
        keys = {
            "PATH",
            "HOME",
            "TMPDIR",
            "TEMP",
            "LANG",
            "LC_ALL",
            "SSL_CERT_FILE",
            "REQUESTS_CA_BUNDLE",
            "PLAYWRIGHT_BROWSERS_PATH",
            "DB_BROWSER_PATH",
            "DB_FONT_PATH",
            "PYTHONUTF8",
        }
        if job["phase"] == "execute":
            keys.update({"SILICONFLOW_API_KEY", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"})
        env = {k: v for k, v in os.environ.items() if k in keys}
        rc = 1
        try:
            if not (folder / "cancel").exists():
                with (folder / "process.log").open("wb") as log:
                    proc = subprocess.Popen(
                        cmd,
                        cwd=folder,
                        env=env,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    while proc.poll() is None:
                        (folder / "heartbeat").touch()
                        if (folder / "cancel").exists() or time.time() > job["deadline"]:
                            os.killpg(proc.pid, signal.SIGTERM)
                            try:
                                proc.wait(timeout=15)
                            except subprocess.TimeoutExpired:
                                os.killpg(proc.pid, signal.SIGKILL)
                            break
                        time.sleep(0.35)
                    rc = proc.wait()
        finally:
            write_json(folder / "exit.json", {"code": rc, "time": time.time()})


if __name__ == "__main__":
    supervise(Path(sys.argv[1]).resolve())
