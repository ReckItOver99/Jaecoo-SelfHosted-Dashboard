# Moving a Windows install to an Ubuntu server

This moves the code, the data (`%USERPROFILE%\.jaecoo_web`) and the `.env` settings so the
server carries on with the same car sign-in, history and stats. You don't have to sign in again.

The commands assume the project folder is called `jaecoo`. Rename it, or change the commands, if yours isn't.

Replace `user@server` with your SSH login. With MagicDNS this is usually the server's Tailscale name.

## 1. Stop the Windows server first

Close the window running `python run.py` (Ctrl+C), or run this in PowerShell:

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object CommandLine -like '*run.py*' | ForEach-Object { Stop-Process -Id $_.ProcessId }
```

Keep it stopped, and don't run both again:

- **Same account.** Two copies using the same token refresh it against each other and log each
  other out. Both would also poll the cloud.
- **SQLite WAL.** `jaecoo.db` runs in WAL mode, so recent writes may still be in `jaecoo.db-wal`.
  Stop the server so nothing writes while you copy. Then copy `jaecoo.db-wal` and `jaecoo.db-shm`
  along with the DB. The archive below takes the whole folder, so they're included, and SQLite
  replays them the next time it opens the DB.

## 2. Package and copy (Windows PowerShell)

```powershell
cd C:\path\to\parent-folder      # the folder that contains your jaecoo folder
tar -czf $env:TEMP\jaecoo-app.tgz --exclude=jaecoo/.venv --exclude=jaecoo/.env --exclude=__pycache__ --exclude=.pytest_cache jaecoo
tar -czf $env:TEMP\jaecoo-data.tgz -C $env:USERPROFILE .jaecoo_web

scp $env:TEMP\jaecoo-app.tgz $env:TEMP\jaecoo-data.tgz user@server:/tmp/
scp C:\path\to\parent-folder\jaecoo\.env user@server:/tmp/jaecoo.env
```

If you'd rather not use scp, Taildrop works too:
`tailscale file cp $env:TEMP\jaecoo-app.tgz $env:TEMP\jaecoo-data.tgz C:\path\to\parent-folder\jaecoo\.env server:`.
Then on the server run `sudo tailscale file get /tmp/` and `mv /tmp/.env /tmp/jaecoo.env`.

The data archive holds `token.json`, `jaecoo.db` (plus any `-wal`/`-shm`), `session.key`,
`vehicle.json`, `wake_state.json` and `certs/`. Treat it as a secret, and delete it from `%TEMP%` when you're done.

## 3. Install (server)

```bash
cd /tmp && tar -xzf jaecoo-app.tgz
sudo bash /tmp/jaecoo/deploy/install.sh     # creates user, /opt/jaecoo, /var/lib/jaecoo, /etc/jaecoo/jaecoo.env
```

## 4. Restore data and config (server)

```bash
sudo systemctl stop jaecoo

# data
sudo tar -xzf /tmp/jaecoo-data.tgz -C /var/lib/jaecoo --strip-components=1
sudo chown -R jaecoo:jaecoo /var/lib/jaecoo
sudo find /var/lib/jaecoo -type d -exec chmod 700 {} +
sudo find /var/lib/jaecoo -type f -exec chmod 600 {} +

# config: the Windows .env has the same format; strip CRLF (systemd would keep the \r)
sudo install -m 600 -o root -g root /tmp/jaecoo.env /etc/jaecoo/jaecoo.env
sudo sed -i 's/\r$//' /etc/jaecoo/jaecoo.env
sudo sed -i '/^[[:space:]]*JAECOO_DATA_DIR[[:space:]]*=/d' /etc/jaecoo/jaecoo.env   # the unit sets it
sudo grep -E '^(WEB_HOST|WEB_PORT)=' /etc/jaecoo/jaecoo.env                        # want 127.0.0.1 / 8765

sudo systemctl start jaecoo
journalctl -u jaecoo -n 50 --no-pager

# clean up the copies containing secrets
shred -u /tmp/jaecoo.env /tmp/jaecoo-data.tgz 2>/dev/null || rm -f /tmp/jaecoo.env /tmp/jaecoo-data.tgz
```

## 5. Publish it on the tailnet

```bash
sudo tailscale serve --bg --https=443 http://127.0.0.1:8765
tailscale serve status        # shows https://<server>.<tailnet>.ts.net
```

Open that URL from your phone and enter `WEB_PASSWORD`. The car account should already be signed in.
If the log shows the token being rejected, sign in again with **Account → Email me a code**.
