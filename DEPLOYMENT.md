# Deployment

## Quick install

Run `sudo bash deploy/install.sh` in a fresh checkout. The [README command](README.md#deployment)
requires curl and Bash and downloads the source to `/srv/django-redefine-blog`.

On a fresh server with systemd, the installer can install missing dependencies.

- Ubuntu 22.04, 24.04 and 26.04 use Ubuntu's Docker packages.
- [Debian 12 and 13](https://docs.docker.com/engine/install/debian/),
  [RHEL 9 and 10](https://docs.docker.com/engine/install/rhel/),
  [CentOS Stream 9 and 10](https://docs.docker.com/engine/install/centos/) and
  [Fedora](https://docs.docker.com/engine/install/fedora/) use Docker's package
  repository when installing a new engine.

On other Linux systems, install Git, curl, Python 3, `ss` and Docker Engine with
Compose v2 and Buildx first. If you already have a container engine, resolve any
package conflicts using your distribution's instructions. The installer won't
remove packages for you. Setup prompts are in English regardless of the blog language.

Enter a domain pointing to the server and open TCP ports 80 and 443 for
[Caddy](https://caddyserver.com/docs/command-line#caddy-reverse-proxy), or
press Enter to try the site locally. The installer suggests a language based
on the server locale. Choose an empty blog, a ZIP from `export_blog` or
`backup_blog`, or a new blog with a **Hello World** post and navigation.

```bash
# Try the sample site on this machine.
sudo bash deploy/install.sh --local --demo --language en

# Move a backup to a fresh installation.
sudo bash deploy/install.sh --domain blog.example.com --restore /home/me/my-blog.zip
```

These examples are alternatives. The installer checks the ZIP before importing
it, keeps the original accounts and never passes `--replace`. If the archive
contains GitHub logins, follow the [GitHub setup](OPTIONAL_FEATURES.md#github-login)
and install its dependencies in the image before importing. A new site prompts
for an administrator. Without a terminal, create one with
`sudo docker compose exec web python manage.py createsuperuser`.

### Change the address

Run the installer again in the same directory. Press Enter to keep the
current address. You can also select a mode directly.

- `--local` listens on loopback. The installer starts at port 8000 and
  prints the selected port. For a remote server, use an SSH tunnel such as
  `ssh -L 8000:127.0.0.1:8000 user@server`, then open `http://127.0.0.1:8000/`.
- `--domain blog.example.com` enables automatic HTTPS. The installer checks
  the certificate and the local proxy. Check public DNS and firewall rules
  separately.
- `--proxy blog.example.com` keeps your existing HTTPS proxy. The installer
  prints an Nginx snippet for your TLS server block. Review it before editing
  your configuration. Test with `sudo nginx -t` before reloading Nginx.
- `--port 8001` sets the loopback port. Update your own proxy or SSH tunnel
  if you change it.

Keep a private copy of `.env`. Repeating setup reuses the database, uploads
and keys. The installer leaves hand-written environment files alone.
It does not pull updates. To back up the site, run the command printed at
the end and move the ZIP off the server.

The default mail backend discards mail, including password resets. With
this backend the installer disables registration and comment emails on
newly created and imported sites. Configure SMTP using [.env.example](.env.example),
run `sudo docker compose up -d --force-recreate web proxy`, then enable those
options in Site Configuration.

## Manual installation

The repository includes examples for a small Linux server running PostgreSQL,
Gunicorn, systemd and Nginx. They assume the project lives at
`/srv/django-redefine-blog`; change that path and `example.com` before using
them.

## Environment

Copy `.env.example` to `/etc/django-redefine-blog.env` and replace every sample
value. At minimum, set:

```env
DJANGO_SECRET_KEY=a-long-random-value
DJANGO_ALLOWED_HOSTS=example.com,www.example.com
DJANGO_CSRF_TRUSTED_ORIGINS=https://example.com,https://www.example.com
DB_ENGINE=postgresql
DB_NAME=django_blog
DB_USER=django_blog
DB_PASSWORD=change-me
DB_HOST=127.0.0.1
CACHE_BACKEND=redis
CACHE_URL=redis://127.0.0.1:6379/1
```

Django does not read this file on its own. The supplied systemd unit loads it
with `EnvironmentFile=`. Keep it outside the repository and make it readable
only by the service account.

For SMTP on port 587, set `EMAIL_USE_TLS=1` and `EMAIL_USE_SSL=0`. Servers using
implicit TLS on port 465 can use `blog.email_backend.SMTPSSLBackend` with
`EMAIL_USE_SSL=1` and `EMAIL_USE_TLS=0`.

## Install and update

Use one worker with LocMemCache or configure `CACHE_BACKEND=redis` and
`CACHE_URL` to share cache invalidation, hourly PV deduplication and
cache-backed rate limits across workers. Start Gunicorn from the project
directory so it reads `gunicorn.conf.py`. With LocMemCache it limits Gunicorn
to one worker, even after a resize. The Compose setup runs three
workers with Redis.

Stop older workers before migrating to persistent traffic totals. The
migration counts the detail still in the database. Portable backups include
cumulative totals by default, and `--include-traffic` also keeps recent
detail. Restoring a pre-migration backup rebuilds totals from any detail it
contains. UV counts distinct network address digests over time. Multiple
visitors can share one address, and a visitor's address can change.

Create a virtual environment in the project directory and install the
production requirements:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-production.txt
```

Run Redis as a private service reachable by the application. Login limits are
shared across the admin, HTML and AJAX login routes by client IP (10 requests
per 15 minutes). All application workers must use the same cache
and key prefix; process-local memory does not coordinate limits across workers.
The included Docker Compose stack already selects Redis. Trust forwarded client
addresses only when the proxy replaces the header, as in the supplied examples.

Load the environment in the deployment shell, then prepare Django:

```bash
set -a
. /etc/django-redefine-blog.env
set +a

python manage.py check --deploy --settings=config.settings_production
python manage.py migrate --settings=config.settings_production
python manage.py collectstatic --noinput --settings=config.settings_production
python manage.py rebuild_search_index --settings=config.settings_production
```

Install the supplied service and Nginx configuration after editing their paths
and domain names:

```bash
sudo cp deploy/django-redefine-blog.service /etc/systemd/system/
sudo cp deploy/nginx.conf.example /etc/nginx/sites-available/django-redefine-blog
sudo ln -s /etc/nginx/sites-available/django-redefine-blog /etc/nginx/sites-enabled/
sudo systemctl daemon-reload
sudo systemctl enable --now django-redefine-blog
sudo nginx -t
sudo systemctl reload nginx
```

Check `https://example.com/health/` after each deployment. It returns 503 if
Django can't reach the database or the configured Redis server. During a Redis
outage readers can still open posts, but sign-ins and writes must wait.

`STATIC_ROOT` and a local `MEDIA_ROOT` should be outside the checkout and
writable by the service account. Nginx serves both directly; never configure it
to execute anything below the media directory. When an S3-compatible media
backend is enabled, Nginx continues to serve only static files and Django emits
media URLs for the configured public domain. See
[OPTIONAL_FEATURES.md](OPTIONAL_FEATURES.md#s3-compatible-media-storage).

## Backups

`backup_blog` creates a timestamped zip containing database content and uploaded
media:

```bash
python manage.py backup_blog --directory /srv/backups/django-redefine-blog
```

The systemd timer runs this command daily. The zip contains password hashes
and private site data. Keep it outside the media and static directories and
copy it off the server. If you used to serve backups from a public directory,
move them and clear any cached copies.

Several posts can share a cover. Removing one post leaves the file in place.
The backup service runs `cleanup_orphan_uploads` after each backup. It checks
which files are still in use and skips files modified in the last 72 hours
by default when scanning the upload directories. To preview a manual cleanup,
run `python manage.py cleanup_orphan_uploads --dry-run`.

### Existing Compose volumes

For local storage, Compose mounts `media_data` at `/srv/django-redefine-blog/media`.
Django and Nginx use the `uploads/` directory inside it. A restore can
rename that directory while the volume stays mounted.

If your files are still at the root of the old volume, stop the stack and
back up the volume before upgrading. Move its contents into `uploads/`,
keeping the same ownership and relative paths. For example,
`cover/photo.jpg` becomes `uploads/cover/photo.jpg`. Check a few existing
image URLs after restarting. New volumes need no migration.

### Restoring a backup

Run the migrations on the target site, then check the zip.

```bash
python manage.py import_blog /path/to/blog-backup.zip --check
```

If the backup contains GitHub logins, enable GitHub login and run
`python manage.py migrate` on the new server first. New backups keep account
links and email verification records. Set the OAuth credentials separately.

This checks the zip, media references and any file checksums in the backup.
It leaves the database and uploads alone. Older backups have no per-file
checksums.

Check the list of excluded directories. A local restore keeps those folders
if they're already there. Copy missing files from their separate backup.
The command also counts extra accounts on the target site. They stay in
place after a restore, so review their access, especially for superusers.

Try a full restore with a separate database and an empty media directory.
The check can't tell you whether the database will accept every row.

Stop writes while backing up or restoring the site. Save a copy of the
current database and uploads first. Check which files would be overwritten
or removed. Even on an empty database, you need `--replace` for a non-empty
local media directory or matching keys in object storage. A local restore
replaces the whole directory apart from the exclusions listed above.

```bash
python manage.py import_blog /path/to/blog-backup.zip --replace
```

If rollback fails, keep the `blog-recovery-*` directory printed by the
command. Local originals are in `previous-media/`. For object storage, run
`--replace` from a writable, persistent backup directory. The old objects
are kept beside the zip under their original keys until the restore or
rollback succeeds.

Exit code 2 with `Restore committed` means the data is already in place.
Once the shared cache is available, refresh it without importing again.

```bash
python manage.py refresh_blog_cache
```

If you use LocMemCache, restart the web worker to clear its own cache.

For the container setup, see [OPTIONAL_FEATURES.md](OPTIONAL_FEATURES.md).

## Upgrading account verification

Set a unique random `DJANGO_SECRET_KEY` before starting the web service. Keep the
same private key across workers and restarts. Generate a new value with
`python -c "import secrets; print(secrets.token_urlsafe(48))"`.

Run `python manage.py migrate` with the new release before serving traffic.
Pending registrations from before this migration are held for review because
older releases also created these records for suspended users. Review these
accounts individually. Enable a clearly identified, genuine registration by
setting its `PendingRegistration.activation_allowed` flag to true, then request
a fresh activation email. Review its creation date before running the expired
registration cleanup. Active accounts and existing comments are preserved.
Email changes now require a confirmation button after the link opens.
