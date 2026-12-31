# Deployment on a Linux server

From a fresh clone to a running app, on Ubuntu or Debian with nginx and supervisor.

```
phone ── https ──> nginx :443 ──> app on 127.0.0.1:8010 (one process, kept running by supervisor)
```

The examples use the Linux user `nnnpooh`, the folder `/home/nnnpooh/receipt-reader` and the address
`receipts.example.com`. Work as that user, not as root; `sudo` is written where it is needed.

## Before you start

- The code is committed and pushed. Not in the repository, on purpose: `.env` and `prototype_1/data`.
- The address has a DNS record that points to the server. With Cloudflare as "DNS only", visitors reach nginx directly,
  so nginx needs its own certificate (step 7).
- Ports 80 and 443 are open. Port 8010 stays closed: only nginx uses it, on the server itself.
- At hand: the OpenRouter API key, and the Google client ID and secret.

## 1. Programs

```
sudo apt update
sudo apt install -y git curl nginx supervisor certbot python3-certbot-nginx
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Log out and in again, so that `uv` is found. It also downloads the right Python by itself.

## 2. Clone

```
cd ~
git clone https://github.com/nirand-projects/receipt-reader.git
cd receipt-reader
uv sync --frozen --no-dev
mkdir -p ~/logs
```

For a private repository, GitHub asks for a login. Simplest for a server is a read-only deploy key:
`ssh-keygen -t ed25519`, add `~/.ssh/id_ed25519.pub` on GitHub under the repository's Settings > Deploy keys, and
clone `git@github.com:nirand-projects/receipt-reader.git` instead.

## 3. Settings

```
cd ~/receipt-reader/prototype_1
cp .env.example .env
chmod 600 .env
nano .env
```

Fill in `APP_ALLOWED_HOSTS` (your address, without `https://`), `APP_AI_API_KEY`, `APP_GOOGLE_CLIENT_ID` and
`APP_GOOGLE_CLIENT_SECRET`.

## 4. Data: start empty, or move it from the old computer

**Start empty.** Create the account you sign in with; this also creates the database:

```
cd ~/receipt-reader/prototype_1
uv run --no-sync python -m app.account create
```

An empty app starts again at receipt R-000001. If your spreadsheet already has rows with these numbers, the app refuses
to send such a receipt. Then move the data instead, or choose another spreadsheet.

**Or move everything** (receipts, account, Google sign-in). First stop the app on the old computer. Then, on that computer,
in the repository folder:

```
scp -r prototype_1/data nnnpooh@receipts.example.com:receipt-reader/prototype_1/
```

and on the server:

```
chmod -R go= ~/receipt-reader/prototype_1/data
cd ~/receipt-reader/prototype_1
uv run --no-sync python -m app.account show
```

If it says there is no account yet, run `create` as above. **From now on use only the server.** Two copies would give the
same number to different receipts. On the old computer, also stop the Cloudflare Tunnel, in the repository folder:
`docker compose -f docker-compose-tunnel.yml down`.

## 5. Try it by hand

```
cd ~/receipt-reader/prototype_1
../.venv/bin/python -m app.main
```

In a second window, `curl -I http://127.0.0.1:8010/login` must answer `200 OK`. Stop the app with Ctrl+C.

## 6. Supervisor

If your user or folder differs, change them in the copied file.

```
cd ~/receipt-reader/prototype_1
sudo cp deploy/supervisord.conf /etc/supervisor/conf.d/receipt-reader.conf
sudo supervisorctl reread
sudo supervisorctl update
sudo supervisorctl status receipt-reader
```

It must say `RUNNING` after about 5 seconds. The app now also starts with the server. Its log is
`~/logs/receipt-reader.log`.

## 7. nginx and the certificate

The certificate comes first, because nginx refuses a config that names a missing one:

```
sudo certbot certonly --nginx -d receipts.example.com --deploy-hook "systemctl reload nginx"
```

It is renewed by itself. Then the site; put your address in the first line:

```
SITE=receipts.example.com
cd ~/receipt-reader/prototype_1
sed "s/receipts\.example\.com/$SITE/g" deploy/nginx.conf | sudo tee /etc/nginx/sites-available/receipt-reader >/dev/null
sudo ln -s /etc/nginx/sites-available/receipt-reader /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

## 8. Check

1. Open `https://<your address>` in a private window: only the sign-in page may appear.
2. Sign in, and add a receipt from the phone.
3. If something is wrong, see [Problems](#problems).

## 9. Connect Google

Skip this if you moved the data and **Settings** in the app says "Connected".

Google sends the browser back to `127.0.0.1`, so this goes through an SSH tunnel. On your own PC, with the app stopped there
(it uses the same port):

```
ssh -L 8010:127.0.0.1:8010 nnnpooh@receipts.example.com
```

Leave that window open. On the PC, open <http://127.0.0.1:8010/settings>, sign in to the app, press **Connect and choose
spreadsheet**, and pick the file. Then press **Write test row**. Afterwards the SSH window can be closed; the tunnel is needed
again only to connect or to change the spreadsheet.

Setting up the Google project itself is described in [README.md](../README.md#connect-google-once-on-the-pc).

## Later

**Back up.** Everything is in `prototype_1/data`. Keep the file somewhere else than on this server; it contains the Google
sign-in too.

```
sudo supervisorctl stop receipt-reader
tar -czf ~/receipts-$(date +%F).tar.gz -C ~/receipt-reader/prototype_1 data
chmod 600 ~/receipts-*.tar.gz
sudo supervisorctl start receipt-reader
```

**Update.** Back up first: the database is changed to the new version when the app starts.

```
cd ~/receipt-reader
git pull
uv sync --frozen --no-dev
sudo supervisorctl restart receipt-reader
```

The configs in `/etc` are copies. If `deploy/` changed, repeat step 6 or 7.

**Forgotten password.** `cd ~/receipt-reader/prototype_1`, then `uv run --no-sync python -m app.account password`.

## Problems

| What you see | Why, and what to do |
|---|---|
| "Unknown host name" | The address is missing from `APP_ALLOWED_HOSTS` in `.env`. Restart the app after changing it |
| 502 Bad Gateway | The app is not running: `sudo supervisorctl status receipt-reader`, then `tail -50 ~/logs/receipt-reader.log` |
| supervisor says `FATAL` or `BACKOFF` | Wrong path or user in the config, `~/logs` is missing, or port 8010 is taken: `ss -ltnp \| grep 8010` |
| 413, or "too large to send at once" | `client_max_body_size` in the nginx config |
| "This request came from another website" | nginx does not pass on `Host`: use `deploy/nginx.conf` as it is |
| Signing in works, but the sign-in page comes back | Opened with `http://` instead of `https://` |
| "Too many wrong passwords" | Wait 15 minutes, or restart the app |
| "This month" or times are wrong | `TZ` in the supervisor config |
| "readonly database" | Files in `prototype_1/data` belong to root: `sudo chown -R nnnpooh: ~/receipt-reader/prototype_1/data` |
