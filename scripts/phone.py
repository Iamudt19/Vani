"""Configure and manage the optional Asterisk + Linphone local demo."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / ".runtime" / "telephony"
COMPOSE = ROOT / "telephony" / "compose.yaml"


def private_address(value: str) -> str:
    address = ipaddress.IPv4Address(value)
    if not (address.is_private or address.is_loopback) or address.is_unspecified or address.is_multicast:
        raise ValueError("Use this computer's private Wi-Fi IPv4 address, or 127.0.0.1")
    return str(address)


def write_private(path: Path, content: str, mode: int = 0o600):
    path.write_text(content)
    path.chmod(mode)


def configure(address: str, language: str = "en", runtime: Path = RUNTIME):
    address = private_address(address)
    if language not in ("en", "hi", "hinglish"):
        raise ValueError("Choose en, hi or hinglish")
    runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
    runtime.chmod(0o700)
    config = runtime / "asterisk"
    config.mkdir(exist_ok=True, mode=0o700)
    account_file = runtime / "account.json"
    if account_file.exists():
        account = json.loads(account_file.read_text())
        password = account["password"]
        if len(password) != 32 or any(c not in "0123456789abcdef" for c in password):
            raise ValueError("Invalid saved SIP password; restore the generated account file")
    else:
        password = secrets.token_hex(16)
    reception_password=account.get('reception_password') if account_file.exists() else None
    if not reception_password:reception_password=secrets.token_hex(16)
    if len(reception_password)!=32 or any(c not in '0123456789abcdef' for c in reception_password):
        raise ValueError('Invalid saved reception password')
    account = dict(server=address, username="6001", password=password, port=5060,
                   transport="UDP", extension="100", language=language,
                   reception_username='6002',reception_password=reception_password)
    write_private(account_file, json.dumps(account, indent=2) + "\n")
    write_private(config / "pjsip.conf", f"""[global]
type=global
endpoint_identifier_order=username

[transport-udp]
type=transport
protocol=udp
bind=0.0.0.0:5060
local_net=127.0.0.1/32
external_media_address={address}
external_signaling_address={address}
external_signaling_port=5060

[6001]
type=endpoint
transport=transport-udp
context=from-linphone
disallow=all
allow=ulaw,alaw
auth=6001-auth
aors=6001
direct_media=no
force_rport=yes
rewrite_contact=yes
rtp_symmetric=yes
dtmf_mode=rfc4733
rtp_timeout=60

[6001-auth]
type=auth
auth_type=userpass
username=6001
password={password}

[6001]
type=aor
max_contacts=1
remove_existing=yes

[6002]
type=endpoint
transport=transport-udp
context=reception-only
disallow=all
allow=ulaw,alaw
auth=6002-auth
aors=6002
direct_media=no
force_rport=yes
rewrite_contact=yes
rtp_symmetric=yes
dtmf_mode=rfc4733

[6002-auth]
type=auth
auth_type=userpass
username=6002
password={reception_password}

[6002]
type=aor
max_contacts=1
remove_existing=yes
""", 0o644)  # Readable by Asterisk's container UID; host parent is private.
    write_private(config / "extensions.conf", """[general]
static=yes
writeprotect=yes

[from-linphone]
; Only Vani and the fixed reception endpoint are reachable. No outbound trunks.
exten => 100,1,Answer()
 same => n,Set(TIMEOUT(absolute)=900)
 ; Ubuntu's Asterisk 20 predates UUID(). Read Linux's UUID source instead.
 same => n,Set(VANI_UUID=${FILTER(0-9a-f-,${SHELL(cat /proc/sys/kernel/random/uuid)})})
 ; Packaged 20.6 reports socket closure as -1. TryExec lets a live channel continue.
 same => n,TryExec(AudioSocket(${VANI_UUID},bridge:9092))
 same => n,AGI(transfer.py,prepare,${VANI_UUID})
 same => n,GotoIf($["${VANI_TRANSFER}" != "1"]?done)
 ; A plays the summary to staff only. U records acceptance before bridging.
 same => n,Dial(PJSIP/6002,25,rA(${VANI_SUMMARY})U(vani-accepted^${VANI_UUID}))
 same => n,AGI(transfer.py,report,${VANI_UUID},${DIALSTATUS})
 same => n,ExecIf($["${DIALSTATUS}" != "ANSWER"]?Playback(${VANI_UNAVAILABLE}))
 same => n(done),Hangup()
exten => h,1,AGI(transfer.py,cleanup,${VANI_UUID},${DIALSTATUS})

[vani-accepted]
exten => s,1,AGI(transfer.py,accepted,${ARG1})
 same => n,Return()

[reception-only]
exten => _X!,1,Hangup()
""", 0o644)
    # Compose env values use literal single-quoted paths, including spaces.
    config_path = str(config.resolve()).replace("'", "\\'")
    write_private(runtime / "compose.env", f"VANI_SIP_BIND_IP={address}\n"
                  f"VANI_PHONE_CONFIG='{config_path}'\nVANI_PHONE_LANGUAGE={language}\n")
    write_private(runtime / "linphone-account.txt", f"""Vani local telephone demo — Linphone settings

Use a third-party SIP account. No Linphone community account is needed.
Username / authentication user: 6001
Password: {password}
Domain / SIP server: {address}:5060
SIP identity: sip:6001@{address}
Transport: UDP
Media encryption: None (local demo)
Outbound proxy: leave empty
STUN / ICE: off

Dial: sip:100@{address}:5060 (or dial 100)
Language: {language}

Wait for Vani to finish before speaking. Use fictional patient details.
For numbers and demo codes, enter digits then #. Press * to clear.
No SMS, emailed links, online payment or public telephone number is enabled.

Reception (register on a SECOND device or softphone):
Username / authentication user: 6002
Password: {reception_password}
Domain / SIP server: {address}:5060
SIP identity: sip:6002@{address}
Use the same UDP, encryption, STUN and proxy settings as above.
Ask Vani to connect reception. Answer within 25 seconds and listen to the
private summary; then the caller is connected. This account cannot dial out.
""")
    return runtime / "linphone-account.txt"


def docker_command():
    found = shutil.which("docker")
    if found:
        return found
    bundled = Path("/Applications/Docker.app/Contents/Resources/bin/docker")
    if bundled.is_file():
        return str(bundled)
    raise RuntimeError("Docker CLI is missing. Install and start Docker Desktop or Colima, then retry.")


def stop_relay():
    ready = RUNTIME / 'udp-relay.pid'
    if ready.exists():
        pid = int(ready.read_text())
        result = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'command='], capture_output=True, text=True)
        if str(ROOT / 'server/telephony/colima_udp.py') in result.stdout and ' client ' in result.stdout:
            os.kill(pid, signal.SIGTERM)
            for _ in range(40):
                if not ready.exists():break
                time.sleep(.1)
        ready.unlink(missing_ok=True)


def start_relay(context):
    stop_relay()
    colima = shutil.which('colima')
    if not colima:
        raise RuntimeError('Colima command is missing; cannot start the SIP/RTP relay')
    account = json.loads((RUNTIME / 'account.json').read_text())
    ready = RUNTIME / 'udp-relay.pid'
    profile = context.removeprefix('colima-') if context.startswith('colima-') else 'default'
    with (RUNTIME / 'udp-relay.log').open('ab') as log:
        process = subprocess.Popen([sys.executable, str(ROOT / 'server/telephony/colima_udp.py'),
            'client', '--address', account['server'], '--colima', colima, '--profile', profile,
            '--ready', str(ready)], stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(250):
        if ready.exists():
            print('Colima SIP/RTP relay ready on ' + account['server'])
            return
        if process.poll() is not None:
            raise RuntimeError('Colima relay failed. Inspect .runtime/telephony/udp-relay.log')
        time.sleep(.1)
    process.terminate()
    raise RuntimeError('Colima relay timed out. Inspect .runtime/telephony/udp-relay.log')


def compose(arguments):
    docker = docker_command()
    if not (RUNTIME / "compose.env").exists():
        raise RuntimeError("Configure Linphone first: scripts/phone.py configure --address YOUR_MAC_WIFI_IP")
    probe = subprocess.run([docker, "compose", "version"], capture_output=True, timeout=15)
    if probe.returncode == 0:
        command = [docker, "compose"]
    elif standalone := shutil.which("docker-compose"):
        command = [standalone]
    else:
        raise RuntimeError("Docker Compose is missing. Install Docker Desktop or run brew install docker-compose.")
    command += ["--env-file", str(RUNTIME / "compose.env"), "-f", str(COMPOSE)]
    environment = os.environ.copy()
    context = subprocess.check_output([docker, "context", "show"], text=True).strip()
    if context.startswith("colima"):
        # The Docker daemon runs inside a VM and cannot bind the Mac's address.
        # SIP still advertises the Mac address from the generated pjsip config.
        environment["VANI_SIP_BIND_IP"] = "0.0.0.0"
    if arguments[0] == 'down':stop_relay()
    result = subprocess.call(command + arguments, cwd=ROOT, env=environment)
    if result == 0 and arguments[0] == 'up' and context.startswith('colima'):
        start_relay(context)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    config = commands.add_parser("configure", help="Generate a private SIP account and dialplan")
    config.add_argument("--address", required=True, help="Mac Wi-Fi IPv4, or 127.0.0.1 for same-Mac tests")
    config.add_argument("--language", choices=("en", "hi", "hinglish"), default="en")
    for name in ("up", "down", "status", "logs", "check", "account"):
        commands.add_parser(name)
    args = parser.parse_args()
    try:
        if args.action == "configure":
            path = configure(args.address, args.language)
            print(f"Linphone settings saved to {path}\nSIP username: 6001 · Dial: 100")
            return
        if args.action == "account":
            path = RUNTIME / "linphone-account.txt"
            if not path.exists():
                raise RuntimeError("Run configure first")
            print(path.read_text())
            return
        actions = {
            "up": ["up", "--build", "-d"], "down": ["down"], "status": ["ps", "-a"],
            "logs": ["logs", "--tail", "60", "-f"],
            "check": ["run", "--rm", "--no-deps", "bridge", "python", "-m", "server.telephony.bridge", "--check"],
        }
        raise SystemExit(compose(actions[args.action]))
    except (RuntimeError, ValueError, OSError, KeyError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
