"""IPv6 containment while a tunnel is up ("everything goes through the VPN").

SoftEther 4.44 pushes no IPv6, so on a dual-stack host every IPv6 packet leaves
through the ISP even while IPv4 is inside the tunnel. Browsers use Happy
Eyeballs and prefer IPv6, so a "what is my IP" page shows the ISP's IPv6
address and the VPN looks like it does nothing - that is the M6 leak, seen from
the user's side.

Containment is **one Windows Firewall outbound block rule** for IPv6, not
`Disable-NetAdapterBinding ms_tcpip6`:

* a rule is instant, applies to every application (not just the browser), and
  is removed with one command - no adapter state is left behind;
* disabling the binding restarts the physical NIC, which drops the very
  tunnel that NIC carries;
* the rule excludes loopback (`::/1` + `8000::/1`) so `::1` still works.

Adding or removing a firewall rule needs Administrator, so the first connect
shows one UAC prompt. If it is declined the tunnel keeps working and the leak
is reported, never hidden. `release()` is idempotent and is the only thing
`disconnect` has to call to put the host back exactly as it was.
"""

from __future__ import annotations

import os
import subprocess

from . import leaks, netutil

RULE_NAME = "vpngate-ipv6-block"

# Every IPv6 destination except loopback: ::/1 and 8000::/1 together cover the
# whole space, and the firewall does not filter ::1 anyway.
REMOTE_IPV6 = "::/1,8000::/1"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
UAC_DECLINED = 9009


def _run(cmd: list[str], *, timeout: float = 120.0) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    output = (completed.stdout or "") + (completed.stderr or "")
    return completed.returncode, output.strip()


def _powershell(script: str, *, timeout: float = 60.0) -> tuple[int, str]:
    return _run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=timeout,
    )


def _add_args() -> list[str]:
    return [
        "advfirewall", "firewall", "add", "rule",
        f"name={RULE_NAME}",
        "dir=out",
        "action=block",
        "protocol=any",
        f"remoteip={REMOTE_IPV6}",
        "profile=any",
        "enable=yes",
    ]


def _delete_args() -> list[str]:
    return ["advfirewall", "firewall", "delete", "rule", f"name={RULE_NAME}"]


def _elevated_netsh(args: list[str], *, timeout: float = 180.0) -> tuple[int, str]:
    """Run netsh elevated with one UAC prompt and wait for its exit code.

    Start-Process -Verb RunAs throws when the prompt is declined; that is
    reported as UAC_DECLINED instead of being mistaken for a firewall error.
    """
    quoted = ",".join("'" + arg.replace("'", "''") + "'" for arg in args)
    script = (
        "try { $p = Start-Process -FilePath 'netsh.exe' -ArgumentList "
        f"{quoted} -Verb RunAs -Wait -PassThru -WindowStyle Hidden }} "
        f"catch {{ exit {UAC_DECLINED} }}; "
        f"if ($p) {{ exit $p.ExitCode }} else {{ exit {UAC_DECLINED} }}"
    )
    return _powershell(script, timeout=timeout)


def _netsh(args: list[str], *, timeout: float = 180.0) -> tuple[int, str]:
    """netsh directly when elevated, otherwise through one UAC prompt."""
    if netutil.is_admin():
        return _run(["netsh", *args], timeout=timeout)
    return _elevated_netsh(args, timeout=timeout)


def rule_present() -> bool:
    """Is our outbound IPv6 block rule installed? Reads do not need admin."""
    script = (
        f"@(Get-NetFirewallRule -DisplayName '{RULE_NAME}' "
        "-ErrorAction SilentlyContinue | Where-Object { "
        "$_.Direction -eq 'Outbound' -and $_.Action -eq 'Block' }).Count"
    )
    rc, output = _powershell(script, timeout=30.0)
    text = output.strip().splitlines()[-1] if output.strip() else ""
    if rc != 0 or not text:
        # Fall back to netsh's exit code: 0 = matching rule found.
        rc, _output = _run(
            ["netsh", "advfirewall", "firewall", "show", "rule",
             f"name={RULE_NAME}"],
            timeout=30.0,
        )
        return rc == 0
    try:
        return int(text) > 0
    except ValueError:
        return False


def has_physical_ipv6() -> bool:
    """Does any non-tunnel adapter hold a routable IPv6 address?"""
    from . import config

    nic = config.load().nic_name
    return any(
        not netutil.alias_matches(alias, nic)
        for alias, _address in leaks.ipv6_global_addresses()
    )


def contain(log=None) -> tuple[bool, str]:
    """Install the IPv6 block. Idempotent; returns (active, one-line report)."""
    if rule_present():
        return True, f"IPv6 contained by firewall rule '{RULE_NAME}'"
    if not has_physical_ipv6():
        return True, "no IPv6 on the physical adapters: nothing to contain"

    rc, output = _netsh(_add_args())
    if not rule_present():
        if rc == UAC_DECLINED:
            detail = "the Administrator prompt was declined"
        else:
            detail = output.splitlines()[-1][:200] if output else f"netsh rc={rc}"
        return False, f"IPv6 not contained: {detail}"

    # The rule is installed; measure that IPv6 really cannot leave any more.
    leak, _url = leaks.ipv6_egress()
    if leak:
        return False, f"IPv6 still egresses as {leak} despite the block rule"
    if log is not None:
        log.info(f"ipv6: contained by firewall rule '{RULE_NAME}'")
    return True, f"IPv6 contained by firewall rule '{RULE_NAME}'"


def release(log=None) -> tuple[bool, str]:
    """Remove the IPv6 block. Idempotent; the host goes back to full IPv6."""
    if not rule_present():
        return True, ""
    rc, output = _netsh(_delete_args())
    if rule_present():
        if rc == UAC_DECLINED:
            detail = "the Administrator prompt was declined"
        else:
            detail = output.splitlines()[-1][:200] if output else f"netsh rc={rc}"
        return False, f"IPv6 still blocked: {detail}"
    if log is not None:
        log.info("ipv6: firewall block removed")
    return True, "IPv6 restored (firewall rule removed)"


def status_text() -> str:
    """One line for `status`: contained, or leaking."""
    if rule_present():
        return "contained (firewall rule). Every app is inside the tunnel."
    return "not contained: IPv6 leaves outside the tunnel (`vpngate leak`)"
