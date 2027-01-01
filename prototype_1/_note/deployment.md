# Deployment on a Linux server

From a fresh clone to a running app. There are two servers, connected by WireGuard:

```
phone ── https ──> nginx server (public, VPN 10.66.66.1) ── http inside WireGuard ──> app server (VPN 10.66.66.5), port 8010
```

**`10.66.66.5` is an example.** Put the app server's real VPN address there, everywhere in this document. To find it, run
`ip -4 addr` on the app server and look at the WireGuard interface, often `wg0`.

The other examples use the Linux user `nnnpooh`, the folder `/home/nnnpooh/receipt-reader`, the address
`receipts.example.com`, and Ubuntu or Debian with supervisor on the app server. Work as that user, not as root; `sudo` is
written where it is needed. Steps 1 to 6 are on the **app server**, step 7 is on the **nginx server**.

## Before you start

- The code is committed and pushed. Not in the repository, on purpose: `.env` and `prototype_1/data`.
- The address has a DNS record that points to the nginx server. With Cloudflare as "DNS only", visitors reach nginx
  directly, so nginx needs its own certificate (step 7).
- On the nginx server, ports 80 and 443 are open. On the app server, nothing has to be open to the internet for this app.
- The VPN works: `ping 10.66.66.1` on the app server gets answers.
- At hand: the OpenRouter API key, and the Google client ID and secret.

## 1. Programs

```
sudo apt update
sudo apt install -y git curl supervisor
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
`APP_GOOGLE_CLIENT_SECRET`. Then remove the `# ` in front of these two and fill them in:

```
APP_HOST=10.66.66.5
FORWARDED_ALLOW_IPS=10.66.66.1
```

- `APP_HOST` is the app server's **own** VPN address. The app then listens only there. Don't use `0.0.0.0`: it opens the port
  on every network the server is in, perhaps the internet.
- `FORWARDED_ALLOW_IPS` is the **nginx server**. The app believes only this one about who the visitor is. Without it, all
  visitors look like one, and five wrong passwords by anyone lock out everyone. Never use `*`.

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
scp -r prototype_1/data nnnpooh@10.66.66.5:receipt-reader/prototype_1/
```

(If that computer is not in the VPN, use the address you normally use for SSH to the app server. `receipts.example.com` is
the nginx server, so it does not work here.) Then on the app server:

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

In a second window on the app server:

```
curl -I -H "Host: receipts.example.com" http://10.66.66.5:8010/login
```

With your own address in place of `receipts.example.com`, it must answer `200 OK`. Run the same command on the
**nginx server**: it must answer the same. If it hangs there, a firewall is in the way.

Is a firewall active on the app server? `sudo ufw status` tells. If it is, let only the nginx server in:

```
sudo ufw allow from 10.66.66.1 to any port 8010 proto tcp
```

If it is inactive, every machine in the VPN can reach the sign-in page directly. Turning it on closes that, but also blocks
SSH and the other apps on this server until they have their own rules, so add those first.

Stop the app with Ctrl+C.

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

On the **nginx server**. Do 7a or 7b, whichever you use there.

### 7a. Nginx Proxy Manager (the web interface)

Add a **Proxy Host**:

| Tab | Field | Value |
|---|---|---|
| Details | Domain Names | your address |
| | Scheme | `http` (WireGuard encrypts this part) |
| | Forward Hostname / IP | `10.66.66.5` |
| | Forward Port | `8010` |
| | Cache Assets | off |
| SSL | SSL Certificate | Request a new certificate |
| | Force SSL | on |
| Advanced | Custom Nginx Configuration | the two lines below |

```
client_max_body_size 200m;
proxy_read_timeout 300s;
```

It passes on the visitor's address and the host name by itself.

### 7b. Plain nginx

```
sudo apt install -y nginx certbot python3-certbot-nginx
```

The certificate comes first, because nginx refuses a config that names a missing one:

```
sudo certbot certonly --nginx -d receipts.example.com --deploy-hook "systemctl reload nginx"
```

It is renewed by itself. Then the site. Copy `deploy/nginx.conf` from the repository to this server, and put your address
and the app server's in the first two lines:

```
SITE=receipts.example.com
APP=10.66.66.5
sed "s/receipts\.example\.com/$SITE/g; s/127\.0\.0\.1:8010/$APP:8010/" nginx.conf | sudo tee /etc/nginx/sites-available/receipt-reader >/dev/null
sudo ln -s /etc/nginx/sites-available/receipt-reader /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

## 8. Check

1. Open `https://<your address>` in a private window: only the sign-in page may appear.
2. Sign in, and add a receipt from the phone.
3. On the app server, `tail ~/logs/receipt-reader.log`. The lines of your visit must begin with the phone's **public** address.
   If they begin with `10.66.66.1`, `FORWARDED_ALLOW_IPS` is wrong or nginx does not send `X-Forwarded-For`. If it is another
   private address, such as `172.17.0.1`, the nginx server does not see the visitor's real address itself (a Docker
   setting there). In both cases all visitors share one limit for wrong passwords.
4. With the phone off the VPN, `http://<the app server's public address>:8010`, if it has one, must not open.
5. If something is wrong, see [Problems](#problems).

## 9. Connect Google

Skip this if you moved the data and **Settings** in the app says "Connected".

Google sends the browser back to `127.0.0.1`, so this goes through an SSH tunnel. On your own PC, with the app stopped there
(it uses the same port):

```
ssh -L 8010:10.66.66.5:8010 nnnpooh@10.66.66.5
```

The first `10.66.66.5` is `APP_HOST`. The second is how you reach the app server by SSH; without the VPN, use its usual address.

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

The configs in `/etc` are copies. If `deploy/` changed, repeat step 6 (app server) or 7b (nginx server).

**Forgotten password.** `cd ~/receipt-reader/prototype_1`, then `uv run --no-sync python -m app.account password`.

## Problems

| What you see | Why, and what to do |
|---|---|
| "Unknown host name" | The address is missing from `APP_ALLOWED_HOSTS` in `.env`. Restart the app after changing it |
| 502 Bad Gateway, or 504 after a long wait | 504: the VPN or a firewall, see step 5. 502: the app is not running, or `APP_HOST` and the address in nginx differ: `sudo supervisorctl status receipt-reader`, then `tail -50 ~/logs/receipt-reader.log` |
| supervisor says `FATAL` or `BACKOFF` | Wrong path or user in the config, `~/logs` is missing, or port 8010 is taken: `ss -ltnp \| grep 8010`. "Cannot assign requested address" in the log: `APP_HOST` is not an address of this server, or WireGuard is down. Once it is up: `sudo supervisorctl start receipt-reader` |
| 413, or "too large to send at once" | `client_max_body_size` in the nginx config |
| "This request came from another website" | nginx does not pass on `Host`: see `deploy/nginx.conf` |
| Signing in works, but the sign-in page comes back | Opened with `http://` instead of `https://` |
| "Too many wrong passwords" | Wait 15 minutes, or restart the app. If it happens without wrong passwords of your own, do check 3 of step 8 |
| "This month" or times are wrong | `TZ` in the supervisor config |
| "readonly database" | Files in `prototype_1/data` belong to root: `sudo chown -R nnnpooh: ~/receipt-reader/prototype_1/data` |
