"""Install or resume the Compose stack. Only the host needs this script."""
import argparse
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ENV = Path(".env")
MARKER = "# Created by deploy/install.sh"
COMPOSE = ["docker", "compose", "-f", "compose.yaml", "--env-file", ".env"]
MANAGE = ["web", "python", "manage.py"]
LANGUAGES = ("zh-hans", "zh-tw", "zh-hk", "en", "ja", "fr", "es")
MAIL_OFF = "django.core.mail.backends.dummy.EmailBackend"


def compose(*args, **kwargs):
    return subprocess.run([*COMPOSE, *args], check=True, **kwargs)


def running(service):
    return bool(compose("ps", "--status", "running", "-q", service, stdout=subprocess.PIPE).stdout.strip())


def shell(code, **kwargs):
    return compose("exec", "-T", *MANAGE, "shell", "-v", "0", "-c", code, **kwargs)


def restore(archive):
    # Stream to the container as the app user. Neither the ZIP nor its path goes into .env.
    print("Checking the backup. Accounts and uploads will be restored to an empty site.", flush=True)
    with archive.open("rb") as source:
        shell("""
import shutil, sys, tempfile
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from blog.services.backup import import_archive
if get_user_model().objects.exists():
    raise CommandError("Import cancelled. This site already has accounts.")
with tempfile.NamedTemporaryFile(suffix=".zip") as archive:
    shutil.copyfileobj(sys.stdin.buffer, archive)
    archive.flush()
    print(import_archive(archive.name, check=True), flush=True)
    call_command("import_blog", archive.name)
""", stdin=source)


def has_admin():
    result = shell("from django.contrib.auth import get_user_model; "
                   "print(get_user_model().objects.filter(is_superuser=True, is_staff=True, is_active=True).exists())",
                   stdout=subprocess.PIPE)
    return result.stdout.strip() == b"True"


def setup_site(args):
    state = shell("""
from django.contrib.auth import get_user_model
from blog.models import SiteConfiguration
users = get_user_model().objects
print(int(SiteConfiguration.objects.exists()), int(users.exists()), int(users.filter(is_superuser=True, is_staff=True, is_active=True).exists()))
""", stdout=subprocess.PIPE).stdout.strip().split()
    if len(state) != 3:
        sys.exit("Could not read the site status. Check docker compose logs web.")
    site, users, admin = (flag == b"1" for flag in state)
    if not site and not users and not (args.restore or args.demo) and sys.stdin.isatty():
        choice = input("1 Empty blog   2 Restore a backup   3 Start with Hello World   [1] ").strip()
        if choice == "2":
            args.restore = Path(input("Path to the backup ZIP: ").strip())
        elif choice == "3":
            args.demo = True
        elif choice not in ("", "1"):
            sys.exit("Choose 1, 2 or 3.")

    if args.restore:
        if site or users:
            sys.exit("This site already has data. Use an empty site or omit --restore to resume.")
        restore(args.restore.expanduser())
        admin = has_admin()
    if args.demo and site:
        sys.exit("This site is already set up. Omit --demo to resume.")
    if not admin and sys.stdin.isatty():
        print("Create an administrator account. Your password will not appear as you type.", flush=True)
        compose("exec", "-e", "DJANGO_LANGUAGE_CODE=en", *MANAGE, "createsuperuser")
        # Django can skip creation without a failing exit code when Docker has no TTY.
        if not has_admin():
            sys.exit("No administrator was created. Run the installer again in an interactive Docker terminal.")
        admin = True
    if args.demo:
        if not admin:
            sys.exit("The sample post needs an administrator. Run the installer in an interactive terminal.")
        compose("exec", "-T", *MANAGE, "create_demo")
    if not site:
        shell("""
from django.conf import settings
from blog.models import SiteConfiguration
site = SiteConfiguration.get_config()
if settings.EMAIL_BACKEND == "django.core.mail.backends.dummy.EmailBackend":
    site.comment_registration_enabled = site.comment_email_notifications = False
    site.save(update_fields=["comment_registration_enabled", "comment_email_notifications"])
""")
    return admin


def language():
    locale = (os.getenv("LC_ALL") or os.getenv("LC_MESSAGES") or os.getenv("LANG", ""))
    code = locale.split(".")[0].lower().replace("_", "-")
    if code in {"zh-hk", "zh-mo"}:
        return "zh-hk"
    if code in {"zh-tw", "zh-hant"}:
        return "zh-tw"
    code = code.split("-")[0]
    return code if code in LANGUAGES else "zh-hans"


def hostname(value):
    try:
        name = value.strip().encode("idna").decode("ascii").lower()
    except UnicodeError:
        name = ""
    labels = name.split(".")
    label = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
    if (len(labels) < 2 or len(name) > 253 or labels[-1].isdigit()
            or not all(label.fullmatch(part) for part in labels)):
        sys.exit("Enter a domain such as blog.example.com without a protocol, port or path.")
    return name


def busy(port):
    return bool(subprocess.check_output(["ss", "-Hltn", f"sport = :{port}"]))


def access(args, old):
    port = args.port or old.get("WEB_PORT", "8000")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        sys.exit("WEB_PORT must be a number between 1 and 65535.")
    port = str(int(port))
    if port != old.get("WEB_PORT") and busy(int(port)):
        if args.port:
            sys.exit(f"Port {port} is in use. Choose another with --port.")
        port = next((str(p) for p in range(8001, 8011) if not busy(p)), None)
        if not port:
            sys.exit("Ports 8000 through 8010 are in use. Choose another with --port.")
        print(f"Port 8000 is in use. Using local port {port}.")

    local = old.get("DJANGO_LOCAL_HTTP") == "1"
    previous = "" if local else old.get("DJANGO_ALLOWED_HOSTS", "")
    domain = args.proxy if args.proxy is not None else args.domain
    if args.local:
        domain = ""
    if domain is None and old:
        if sys.stdin.isatty() and not (args.port or args.language or args.restore or args.demo):
            current = previous or "local access"
            value = input(f"Current setting: {current}. Press Enter to keep it, enter a new domain or type local: ").strip()
            domain = "" if value == "local" else value or None
        if domain is None:
            if not local or port == old["WEB_PORT"]:
                return {"WEB_PORT": port}
            domain = ""
    if domain is None:
        domain = input("Blog domain (press Enter for local access only): ").strip()
    if not domain:
        return dict(WEB_PORT=port, DJANGO_LOCAL_HTTP="1", COMPOSE_PROFILES="",
                    DJANGO_ALLOWED_HOSTS="127.0.0.1,localhost",
                    DJANGO_CSRF_TRUSTED_ORIGINS=f"http://127.0.0.1:{port},http://localhost:{port}")

    host = hostname(domain)
    direct = not args.proxy
    if direct and old.get("COMPOSE_PROFILES") == "https":
        own = running("caddy")
    else:
        own = False
    if direct and not own and (busy(80) or busy(443)):
        message = "Nginx detected" if shutil.which("nginx") else "Port 80 or 443 is in use"
        if not sys.stdin.isatty() or input(f"{message}. Use an existing reverse proxy? [y/N] ").lower() not in ("y", "yes"):
            sys.exit(f"{message}. For an existing HTTPS proxy, run again with --proxy {host}.")
        direct = False
    if direct and port in ("80", "443"):
        sys.exit("Automatic HTTPS needs ports 80 and 443. Try --port 8000.")
    return dict(WEB_PORT=port, DJANGO_LOCAL_HTTP="0", COMPOSE_PROFILES="https" if direct else "",
                DJANGO_ALLOWED_HOSTS=host, DJANGO_CSRF_TRUSTED_ORIGINS=f"https://{host}")


def read_env():
    if ENV.is_symlink():
        sys.exit(".env is a symbolic link. No changes made.")
    if not ENV.exists():
        return "", {}
    text = ENV.read_text(encoding="utf-8")
    if not text.startswith(MARKER + "\n"):
        sys.exit("Found a manually configured .env. See OPTIONAL_FEATURES.md to start that site.")
    config = dict(line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#"))
    required = ("WEB_PORT", "DJANGO_ALLOWED_HOSTS", "DJANGO_SECRET_KEY", "DB_PASSWORD", "COMPOSE_PROJECT_NAME")
    if not all(config.get(key) for key in required):
        sys.exit(".env is incomplete. Restore the original file before continuing.")
    return text, config


def new_config():
    project = re.sub("[^a-z0-9_-]", "", Path.cwd().name.lower()).lstrip("_-")
    if not project:
        sys.exit("Choose a directory name containing an ASCII letter or digit.")
    label = f"label=com.docker.compose.project={project}"
    for command in (["ps", "-aq"], ["volume", "ls", "-q"]):
        if subprocess.check_output(["docker", *command, "--filter", label]).strip():
            sys.exit(f"Found containers or volumes for {project}. Restore the original .env before continuing.")
    return dict(COMPOSE_PROJECT_NAME=project, WEB_BIND="127.0.0.1",
                DJANGO_SECRET_KEY=secrets.token_hex(32), DB_PASSWORD=secrets.token_hex(24),
                GUNICORN_CMD_ARGS="--no-control-socket", DJANGO_EMAIL_BACKEND=MAIL_OFF)


def write_env(text, changes):
    # Keep user comments, quotes and optional settings exactly as entered.
    lines = [line for line in (text or MARKER).splitlines() if line.partition("=")[0] not in changes]
    lines.extend(f"{key}={value}" for key, value in changes.items())
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=ENV.parent, prefix=".env.", delete=False) as tmp:
        tmp.write("\n".join(lines) + "\n")
    os.replace(tmp.name, ENV)


def check_site(url, *options, attempts=1):
    for attempt in range(attempts):
        if attempt:
            time.sleep(3)
        result = subprocess.run(
            ["curl", "-fs", "--noproxy", "*", "--max-time", "5", *options, url + "/health/"],
            stdout=subprocess.PIPE,
        )
        if result.returncode == 0 and b'"ok"' in result.stdout:
            return True
    return False


def start_site(config, args=None, changed=False):
    # Only the app can see the database until initialization has finished.
    build = ["--build"] if args and args.build else []
    compose("up", *build, "--wait", "--wait-timeout", "240", "web")
    admin = setup_site(args) if args else False
    recreate = ["--force-recreate"] if changed else []
    compose("up", "--wait", "--wait-timeout", "120", "--no-deps", *recreate, "proxy")
    host = config["DJANGO_ALLOWED_HOSTS"].split(",")[0]
    upstream = f"http://127.0.0.1:{config['WEB_PORT']}"
    local = config.get("DJANGO_LOCAL_HTTP") == "1"
    headers = [] if local else ["-H", f"Host: {host}", "-H", "X-Forwarded-Proto: https"]
    if not check_site(upstream, *headers):
        sys.exit(f"{upstream}/health/ failed. Check docker compose logs --tail=60 web proxy.")
    if config.get("COMPOSE_PROFILES") == "https":
        print("Checking the HTTPS certificate. This may take a minute.", flush=True)
        compose("up", "-d", "--no-deps", "caddy")
        if not check_site(f"https://{host}", "--resolve", f"{host}:443:127.0.0.1", attempts=30):
            sys.exit("HTTPS is not ready. Check DNS, ports 80 and 443, and docker compose logs --tail=60 caddy.")
    return admin


def summary(config, admin):
    host = config["DJANGO_ALLOWED_HOSTS"].split(",")[0]
    upstream = f"http://127.0.0.1:{config['WEB_PORT']}"
    local = config.get("DJANGO_LOCAL_HTTP") == "1"
    url = upstream if local else f"https://{host}"
    if not local and config.get("COMPOSE_PROFILES") != "https":
        print(f"""The blog is listening at {upstream}. Configure your HTTPS proxy for {host}.
For Nginx, check your existing location / before adding this example.

client_max_body_size 110m;
location / {{
    proxy_pass {upstream};
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto https;
    proxy_read_timeout 70s;
}}

Test and reload: sudo nginx -t && sudo systemctl reload nginx
Verify public access: curl -fsS {url}/health/
""")
    print(f"Blog: {url}/\nAdmin: {url}/admin/\nSettings: {ENV.resolve()} (back up separately)")
    if local:
        port = config["WEB_PORT"]
        print(f"Remote preview: ssh -L {port}:127.0.0.1:{port} user@server\nRun the installer again to add a domain.")
    cmd = "sudo docker compose" if os.getenv("SUDO_USER") else "docker compose"
    if not admin:
        print(f"Create an administrator: {cmd} exec -e DJANGO_LANGUAGE_CODE=en web python manage.py createsuperuser")
    if config.get("DJANGO_EMAIL_BACKEND") == MAIL_OFF:
        print("Email is off, including password resets. Set up SMTP before enabling registration or notifications.")
    else:
        print("An email backend is configured. Test delivery before enabling registration.")
    print(f"""Run these commands in {Path.cwd()}
  Status  {cmd} ps
  Logs    {cmd} logs --tail=60 web proxy
  Backup  {cmd} exec -T web python manage.py backup_blog --directory /tmp/blog-backups && {cmd} cp web:/tmp/blog-backups/. ./backups
Keep a copy of the backup off this server.""")


def main():
    parser = argparse.ArgumentParser(description="Install Django Redefine Blog")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local", action="store_true", help="listen on loopback only")
    mode.add_argument("--domain", metavar="DOMAIN", help="set up automatic HTTPS")
    mode.add_argument("--proxy", metavar="DOMAIN", help="use an existing HTTPS reverse proxy")
    data = parser.add_mutually_exclusive_group()
    data.add_argument("--restore", type=Path, metavar="ZIP", help="restore a backup to an empty site")
    data.add_argument("--demo", action="store_true", help="add the example post and navigation")
    parser.add_argument("--port", help="local listening port")
    parser.add_argument("--language", choices=LANGUAGES, help="default blog language")
    args = parser.parse_args()
    os.umask(0o077)
    args.port = args.port or os.environ.pop("WEB_PORT", None)
    # Compose gives exported variables precedence over the saved .env.
    for key in ("WEB_BIND", "WEB_PORT", "DJANGO_ALLOWED_HOSTS", "DB_NAME", "DB_USER",
                "DB_PASSWORD", "COMPOSE_PROFILES", "COMPOSE_PROJECT_NAME"):
        os.environ.pop(key, None)
    if args.restore and not args.restore.expanduser().is_file():
        sys.exit("Backup not found. Enter the full path to the ZIP file.")
    original, old = read_env()
    args.build = not old
    changes = {} if old else new_config()
    changes.update(access(args, old))
    if args.language or not old:
        default = args.language or language()
        if not args.language and sys.stdin.isatty():
            choice = input(f"Blog language ({' / '.join(LANGUAGES)}) [{default}] ").strip().lower()
            if choice and choice not in LANGUAGES:
                sys.exit("Choose a listed language or press Enter to accept the default.")
            default = choice or default
        changes["DJANGO_LANGUAGE_CODE"] = default
    changes = {key: value for key, value in changes.items() if old.get(key, "") != value}
    config = {**old, **changes}
    print(f"Starting the blog. Default language: {config.get('DJANGO_LANGUAGE_CODE', 'en')}", flush=True)
    switched = bool(old and changes)
    was_online = switched and running("proxy")
    if changes:
        write_env(original, changes)
    try:
        if old.get("COMPOSE_PROFILES") == "https" and config.get("COMPOSE_PROFILES") != "https":
            compose("--profile", "https", "stop", "caddy")
        admin = start_site(config, args, changed=switched)
    except (subprocess.CalledProcessError, OSError, SystemExit, KeyboardInterrupt, EOFError):
        if switched:
            print("Setup failed. Restoring the previous configuration.", flush=True)
            write_env(original, {})
            if config.get("COMPOSE_PROFILES") == "https" and old.get("COMPOSE_PROFILES") != "https":
                compose("--profile", "https", "stop", "caddy")
            if was_online:
                start_site(old, changed=True)
            else:
                # A failed first import may have left only web running. Serving
                # the homepage would create a default site and block the retry.
                compose("stop", "proxy")
        raise
    summary(config, admin)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError:
        sys.exit("Setup failed. Check the messages above and docker compose ps, then run bash deploy/install.sh again.")
    except OSError as error:
        sys.exit(f"Setup failed: {error}")
    except (EOFError, KeyboardInterrupt):
        sys.exit("Setup interrupted. Run bash deploy/install.sh in a terminal to continue.")
