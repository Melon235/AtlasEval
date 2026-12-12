"""CLI transport. Do not put raw conversations or secrets in a report."""

import os
import signal
import subprocess
from pathlib import Path


def invoke(
    args: list[str],
    cwd: Path,
    timeout: int,
    env: dict[str, str],
    stdin: bytes = b"",
    *,
    terminate_grace: float = 0,
) -> tuple[int, bytes]:
    with subprocess.Popen(
        args,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    ) as child:
        try:
            stdout, _ = child.communicate(stdin, timeout=timeout)
        except BaseException:
            # Signal only the supervisor first so it can run its own teardown.
            # Even a clean exit here cannot turn an expired attempt into a success.
            try:
                if terminate_grace > 0 and os.name == "posix":
                    child.terminate()
                    child.communicate(timeout=terminate_grace)
            except (OSError, subprocess.TimeoutExpired):
                pass
            finally:
                if child.returncode is None:
                    try:
                        if os.name == "posix":
                            os.killpg(child.pid, signal.SIGKILL)
                        else:
                            child.kill()
                    except ProcessLookupError:
                        pass
                    child.wait()
            raise
        return child.returncode, stdout
