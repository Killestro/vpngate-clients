"""The only module that spawns vpncmd.

SoftEther's CLI client is `vpncmd.exe` shipped *with the VPN Client* (the
System32 stub without hamcore.se2 answers "not installed"). Commands are sent
one per process:

    vpncmd.exe /CLIENT localhost /CMD AccountSet autovpn /SERVER:1.2.3.4:443

Output is localized, so callers must not parse status text. Exit code 0 means
the command was accepted.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

CLIENT_DIRS = [
    r"C:\Program Files\SoftEther VPN Client",
    r"C:\Program Files (x86)\SoftEther VPN Client",
]
EXE_NAME = "vpncmd.exe"


class VpncmdError(RuntimeError):
    pass


@dataclass
class Result:
    args: tuple[str, ...]
    rc: int
    stdout: str
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.rc == 0

    @property
    def output(self) -> str:
        return (self.stdout or "") + (("\n" + self.stderr) if self.stderr else "")


def find_vpncmd(override: str | None = None) -> Path | None:
    """Locate the client's own vpncmd.exe (never the System32 stub)."""
    if override:
        path = Path(override)
        if path.is_file():
            return path
        path = Path(override) / EXE_NAME
        if path.is_file():
            return path
    env = os.environ.get("VPNGATE_VPNCMD")
    if env and Path(env).is_file():
        return Path(env)
    for directory in CLIENT_DIRS:
        candidate = Path(directory) / EXE_NAME
        if candidate.is_file():
            return candidate
    found = shutil.which(EXE_NAME)
    if found:
        path = Path(found)
        # Refuse the System32 stub: the real client lives in its own folder.
        if "system32" not in str(path).lower():
            return path
    return None


class Vpncmd:
    def __init__(
        self,
        path: Path | str | None = None,
        *,
        host: str = "localhost",
        timeout: float = 30.0,
        password: str | None = None,
    ) -> None:
        resolved = Path(path) if path else find_vpncmd()
        if resolved is None or not Path(resolved).is_file():
            raise VpncmdError(
                "vpncmd.exe not found. Install the SoftEther VPN Client and make "
                "sure its own vpncmd.exe exists in 'C:\\Program Files\\SoftEther VPN Client'."
            )
        self.path = Path(resolved)
        self.host = host
        self.timeout = timeout
        self.password = password

    def build(self, *args: str) -> list[str]:
        cmd = [str(self.path), "/CLIENT", self.host]
        if self.password:
            cmd.append(f"/PASSWORD:{self.password}")
        cmd.append("/CMD")
        cmd.extend(args)
        return cmd

    def run(self, *args: str, timeout: float | None = None) -> Result:
        cmd = self.build(*args)
        try:
            completed = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="oem",
                errors="replace",
                timeout=timeout or self.timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise VpncmdError(f"vpncmd timed out after {timeout or self.timeout}s: {' '.join(args)}") from exc
        except OSError as exc:
            raise VpncmdError(f"vpncmd could not start ({exc})") from exc
        return Result(
            args=tuple(args),
            rc=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )

    def run_ok(self, *args: str, timeout: float | None = None) -> str:
        result = self.run(*args, timeout=timeout)
        if not result.ok:
            raise VpncmdError(
                f"vpncmd {' '.join(args)} failed (rc={result.rc}): {result.output.strip()[:500]}"
            )
        return result.stdout
