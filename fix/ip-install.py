#!/usr/bin/python3 -I
"""Install only the dedicated IPv4 IP-refresh transport. No main SSH reload."""
import fcntl
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
CONFIG_DIR = "/etc/ssh/sirus-ip-sync"
UNIT = "sirus-ip-sync.service"
ACCOUNT = "sirusip"
TAG = "sirus-ip-sync-transport"
RULE = ("allow", "from", "0.0.0.0/0", "to", "any", "port", "22422", "proto", "tcp")
COMMANDS = dict(sshd="/usr/sbin/sshd", ufw="/usr/sbin/ufw", sudo="/usr/bin/sudo",
                visudo="/usr/sbin/visudo", ssh_keygen="/usr/bin/ssh-keygen",
                systemctl="/usr/bin/systemctl", ss="/usr/bin/ss", ps="/usr/bin/ps",
                getent="/usr/bin/getent", useradd="/usr/sbin/useradd",
                userdel="/usr/sbin/userdel", groupdel="/usr/sbin/groupdel")
DESTINATIONS = {
    CONFIG_DIR + "/hostkey": 0o600, CONFIG_DIR + "/hostkey.pub": 0o644,
    CONFIG_DIR + "/client.pub": 0o644, CONFIG_DIR + "/sshd_config": 0o644,
    "/usr/local/sbin/sirus-ip-apply": 0o755, "/usr/local/sbin/sirus-ip-receive": 0o755,
    "/etc/sudoers.d/sirus-ip-sync": 0o440,
    "/etc/systemd/system/" + UNIT: 0o644,
}
SUDOERS = 'sirusip ALL=(root) NOPASSWD: /usr/local/sbin/sirus-ip-apply ""\n'
REQUIRED_POLICY = {
    "port": "22422", "addressfamily": "inet", "permitrootlogin": "no",
    "passwordauthentication": "no", "kbdinteractiveauthentication": "no",
    "pubkeyauthentication": "yes", "authenticationmethods": "publickey",
    "permittty": "no", "disableforwarding": "yes",
    "allowusers": ACCOUNT, "forcecommand": "/usr/local/sbin/sirus-ip-receive",
    "permituserenvironment": "no", "permituserrc": "no",
}


class Stop(RuntimeError):
    pass


def run(command, *args, allowed=(0,)):
    result = subprocess.run([COMMANDS[command], *args], capture_output=True, text=True,
                            timeout=60, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                                             "LC_ALL": "C"})
    if result.returncode not in allowed:
        raise Stop(f"{command} failed ({result.returncode})")
    return result.stdout.strip(), result.returncode


def identity(path):
    s = path.lstat()
    return (s.st_dev, s.st_ino, stat.S_IFMT(s.st_mode))


class Installer:
    def __init__(self, root=Path("/"), execute=run):
        self.root = root
        self.run = execute
        self.created = []
        self.account = None
        self.group = None
        self.reload_attempted = False
        self.account_attempted = False
        self.service_attempted = False
        self.firewall_attempted = False

    def path(self, path):
        return self.root / path.lstrip("/")

    def ufw_status(self):
        status, _ = self.run("ufw", "status", "numbered")
        lines = status.splitlines()
        if not lines or lines[0] != "Status: active":
            raise Stop("UFW not active")
        return lines

    def listening(self, port):
        return self.run("ss", "-H", "-lnt", f"sport = :{port}")[0]

    def getent(self, database, name):
        value, code = self.run("getent", database, name, allowed=(0, 2))
        return value if code == 0 else None

    def plan(self):
        if self.run("ps", "-p", "1", "-o", "comm=")[0] != "systemd":
            raise Stop("not systemd")
        if not self.listening(22):
            raise Stop("normal SSH port 22 not listening; use existing console")
        if self.listening(22422):
            raise Stop("dedicated transport port already listening")
        if any(re.search(r"\b22422\b", line) or TAG in line for line in self.ufw_status()):
            raise Stop("existing dedicated transport rule; review manually")
        for path in [CONFIG_DIR, *DESTINATIONS]:
            p = self.path(path)
            if os.path.lexists(p):
                raise Stop(f"existing {path}; review before reinstall")
            # The configuration directory itself is created during installation.
            parent = p.parent
            if path.startswith(CONFIG_DIR + "/"):
                parent = self.path(CONFIG_DIR).parent
            if not parent.is_dir() or parent.is_symlink() or parent.resolve() != parent:
                raise Stop("unexpected installation directory")
            st = parent.stat()
            if st.st_uid != os.geteuid() or st.st_mode & 0o022:
                raise Stop("installation directory not safely owned")
        if self.getent("passwd", ACCOUNT) is not None or self.getent("group", ACCOUNT) is not None:
            raise Stop("dedicated account/group already exists")
        if os.path.lexists(self.path("/nonexistent")):
            raise Stop("dedicated account home unexpectedly exists")
        if self.run("systemctl", "show", "-p", "LoadState", "--value", UNIT,
                    allowed=(0, 1, 4))[0] != "not-found":
            raise Stop("dedicated service already registered or state unknown")

    def mkdir(self, dest):
        p = self.path(dest)
        p.mkdir(mode=0o755)
        self.created.append((p, identity(p)))
        p.chmod(0o755)

    def write(self, dest, contents, mode):
        p = self.path(dest)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        with os.fdopen(fd, "wb") as f:
            s = os.fstat(f.fileno())
            self.created.append((p, (s.st_dev, s.st_ino, stat.S_IFMT(s.st_mode))))
            os.fchmod(f.fileno(), mode)
            f.write(contents)
            f.flush()
            os.fsync(f.fileno())

    def verify_policy(self, config):
        self.run("sshd", "-t", "-f", str(config))
        effective, _ = self.run("sshd", "-T", "-f", str(config))
        settings = {}
        for line in effective.splitlines():
            name, _, value = line.partition(" ")
            settings.setdefault(name, []).append(value)
        expected_policy = dict(REQUIRED_POLICY)
        for field in ("HostKey", "AuthorizedKeysFile"):
            matches = re.findall(r"^" + field + r" ([^\r\n]+)$", config.read_text(), re.M)
            if len(matches) != 1:
                raise Stop(f"unexpected dedicated config: {field}")
            expected_policy[field.lower()] = matches[0]
        expected_policy["listenaddress"] = "0.0.0.0:22422"
        for name, expected in expected_policy.items():
            if settings.get(name) != [expected]:
                raise Stop(f"unexpected effective SSH option: {name}")

    def validate_key(self, key, stage):
        if len(key) > 512 or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+(?: [a-zA-Z0-9._@-]+)?", key):
            raise Stop("invalid dedicated Ed25519 public key")
        pub = stage / "input.pub"
        pub.write_text(key + "\n")
        info, _ = self.run("ssh_keygen", "-l", "-f", str(pub))
        if not info.endswith("(ED25519)"):
            raise Stop("invalid dedicated Ed25519 public key")

    def transport_rows(self):
        return [line for line in self.ufw_status() if re.search(r"\b22422\b",line) or TAG in line]

    def exact_transport(self):
        rows = self.transport_rows()
        return (len(rows) == 1 and re.fullmatch(
            r"\s*\[\s*\d+\]\s+22422/tcp\s+ALLOW IN\s+(?:Anywhere|0\.0\.0\.0/0)\s+#\s*" + TAG + r"\s*",
            rows[0]) is not None)

    def install(self, key):
        self.plan()
        try:
            with tempfile.TemporaryDirectory(prefix="sirus-ip-stage-") as directory:
                stage = Path(directory)
                self.validate_key(key, stage)
                hostkey = stage / "hostkey"
                self.run("ssh_keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(hostkey))
                (stage / "client.pub").write_text("restrict " + key + "\n")
                config = (SOURCE / "ip-sync.conf").read_text()
                staged_config = stage / "sshd_config"
                staged_config.write_text(config.replace(CONFIG_DIR + "/", str(stage) + "/"))
                self.verify_policy(staged_config)
                sudoers = stage / "sudoers"
                sudoers.write_text(SUDOERS)
                sudoers.chmod(0o440)
                self.run("visudo", "-c", "-f", str(sudoers))
                # All validation above is disposable; permanent objects created exclusively.
                self.mkdir(CONFIG_DIR)
                content = {
                    CONFIG_DIR + "/hostkey": hostkey.read_bytes(),
                    CONFIG_DIR + "/hostkey.pub": hostkey.with_suffix(".pub").read_bytes(),
                    CONFIG_DIR + "/client.pub": (stage / "client.pub").read_bytes(),
                    CONFIG_DIR + "/sshd_config": config.encode(),
                    "/usr/local/sbin/sirus-ip-apply": (SOURCE / "ip-apply.py").read_bytes(),
                    "/usr/local/sbin/sirus-ip-receive": (SOURCE / "ip-receive.sh").read_bytes(),
                    "/etc/sudoers.d/sirus-ip-sync": SUDOERS.encode(),
                    "/etc/systemd/system/" + UNIT: (SOURCE / "ip-sync.service").read_bytes(),
                }
                sudo_dest = "/etc/sudoers.d/sirus-ip-sync"
                unit_dest = "/etc/systemd/system/" + UNIT
                for dest, mode in DESTINATIONS.items():
                    if dest not in (sudo_dest, unit_dest):
                        self.write(dest, content[dest], mode)
                self.account_attempted = True
                self.run("useradd", "-r", "-M", "-U", "-d", "/nonexistent", "-s", "/bin/sh", ACCOUNT)
                account = self.getent("passwd", ACCOUNT)
                group = self.getent("group", ACCOUNT)
                af = account.split(":") if account else []
                gf = group.split(":") if group else []
                if (len(af) != 7 or af[0] != ACCOUNT or not af[2].isdigit() or int(af[2]) == 0
                        or af[5:] != ["/nonexistent", "/bin/sh"]):
                    raise Stop("dedicated account identity unexpected")
                if (len(gf) != 4 or gf[0] != ACCOUNT or gf[3] or gf[2] != af[3] or gf[2] == "0"):
                    raise Stop("dedicated group identity unexpected")
                self.account, self.group = account, group
                self.write(sudo_dest, content[sudo_dest], DESTINATIONS[sudo_dest])
                self.write(unit_dest, content[unit_dest], DESTINATIONS[unit_dest])
                self.verify_policy(self.path(CONFIG_DIR + "/sshd_config"))
                self.run("visudo", "-c", "-f", str(self.path("/etc/sudoers.d/sirus-ip-sync")))
                self.reload_attempted = True
                self.run("systemctl", "daemon-reload")
                self.service_attempted = True
                self.run("systemctl", "enable", "--now", UNIT)
                self.run("systemctl", "is-active", "--quiet", UNIT)
                if not self.listening(22422):
                    raise Stop("dedicated service did not bind")
                if self.transport_rows():
                    raise Stop("transport firewall state changed mid-install")
                self.firewall_attempted = True
                self.run("ufw", *RULE, "comment", TAG)
                if not self.exact_transport():
                    raise Stop("dedicated IPv4 firewall rule not independently verified")
                if not self.listening(22):
                    raise Stop("normal SSH listener no longer observable")
                fingerprint, _ = self.run("ssh_keygen", "-l", "-f", str(self.path(CONFIG_DIR + "/hostkey.pub")))
                return content[CONFIG_DIR + "/hostkey.pub"].decode().strip(), fingerprint
        except (Stop, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            if self.rollback():
                raise Stop(f"{exc}; dedicated installation rolled back") from None
            raise Stop(f"{exc}; rollback incomplete, review dedicated transport in console") from None

    def rollback(self):
        # Never remove the files beneath an active or uncertain listener.
        try:
            if self.service_attempted:
                self.run("systemctl", "disable", "--now", UNIT)
                if self.listening(22422):
                    return False
                enabled, _ = self.run("systemctl", "is-enabled", UNIT, allowed=(0, 1, 3, 4))
                if enabled not in ("disabled", "not-found"):
                    return False
            if self.firewall_attempted:
                rows = self.transport_rows()
                if rows:
                    if not self.exact_transport():
                        return False
                    self.run("ufw", "--force", "delete", *RULE)
                    if self.transport_rows():
                        return False
            if self.account_attempted:
                current = self.getent("passwd", ACCOUNT)
                if current is not None:
                    if self.account is None or current != self.account:
                        return False
                    self.run("userdel", ACCOUNT)
                    if self.getent("passwd", ACCOUNT) is not None:
                        return False
                group = self.getent("group", ACCOUNT)
                if group is not None:
                    if self.group is None or group != self.group or group.split(":")[-1]:
                        return False
                    gid = group.split(":")[2]
                    accounts, _ = self.run("getent", "passwd")
                    if any(line.split(":")[3] == gid for line in accounts.splitlines() if line.count(":") >= 6):
                        return False
                    self.run("groupdel", ACCOUNT)
                    if self.getent("group", ACCOUNT) is not None:
                        return False
            for p, expected in reversed(self.created):
                if identity(p) != expected:
                    return False
                if p.is_dir():
                    p.rmdir()
                else:
                    p.unlink()
            if self.reload_attempted:
                self.run("systemctl", "daemon-reload")
            return True
        except (Stop, OSError, subprocess.SubprocessError):
            return False


def main():
    if os.geteuid() != 0:
        raise Stop("root required")
    if len(sys.argv) > 2 or (len(sys.argv) == 2 and sys.argv[1] not in ("--plan", "--install")):
        raise Stop("usage: bash ip-server.sh [--plan|--install]")
    for name, path in COMMANDS.items():
        if not os.access(path, os.X_OK):
            raise Stop(f"missing {name}")
    def interrupted(_signum, _frame):
        raise InterruptedError("installation interrupted")
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    installer = Installer()
    installer.plan()
    print(f"PASS plan: {os.uname().nodename}, isolated SSH 22422; normal SSH 22 untouched.")
    if sys.argv[1:] != ["--install"]:
        return
    key = input("Paste dedicated client Ed25519 PUBLIC key: ")
    if input("Type ENABLE IP SYNC to open the dedicated key-only 22422 endpoint: ") != "ENABLE IP SYNC":
        raise Stop("operator did not authorize installation")
    fd = os.open("/run/lock/sirus-ip-sync-install.lock",
                 os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+") as lock:
        st = os.fstat(lock.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_nlink != 1 or st.st_mode & 0o077:
            raise Stop("unsafe installation lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pub, fingerprint = installer.install(key)
    print("PASS dedicated endpoint installed. Keep existing login and verify new access.")
    print("Pin this dedicated SERVER PUBLIC key on the local controller:")
    print(pub)
    print(fingerprint)


if __name__ == "__main__":
    try:
        main()
    except (Stop, OSError, subprocess.SubprocessError, EOFError, KeyboardInterrupt) as e:
        print(f"STOP: {e}", file=sys.stderr)
        sys.exit(1)
