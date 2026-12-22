# Running the server on an Azure for Students VM

No card and no student offer? Use [`RENDER.md`](RENDER.md) instead.

One small Ubuntu VM runs the whole stack from `docker-compose.yml`: Postgres, the API, the scheduler worker and Caddy (HTTPS). Addresses use [sslip.io](https://sslip.io), so no domain is needed: `api-<ip-with-dashes>.sslip.io` and `heat-<ip-with-dashes>.sslip.io`.

The scripts work on any Ubuntu 22.04/24.04 server. Only the login user and the cloud firewall differ between providers.

## 1. Create the VM (once, in the Azure portal)

Sign up at [azure.microsoft.com/free/students](https://azure.microsoft.com/free/students/) with your college email (no card needed). Then **Virtual machines → Create → Azure virtual machine**:

| Setting | Value |
|---|---|
| Subscription | Azure for Students |
| Resource group | Create new: `simmmer` |
| VM name | `simmmer` |
| Region | (Asia Pacific) Central India |
| Image | Ubuntu Server 24.04 LTS, x64 |
| Size | `Standard_B1ms` (1 vCPU, 2 GB). `Standard_B1s` (1 GB) also works and may be marked free; the setup adds swap |
| Authentication | SSH public key |
| Username | `azureuser` |
| SSH public key source | Use existing public key: paste the contents of `~/.ssh/simmmer_server.pub` |
| Public inbound ports | Allow selected ports: **SSH (22), HTTP (80), HTTPS (443)** |
| Disks → OS disk type | Standard SSD (cheaper than Premium) |
| Management → Auto-shutdown | **Off** (loggers upload day and night) |

**Review + create → Create**, then open the VM and note its **Public IP address**. The portal shows the monthly price before you create; it comes out of the $100 student credit.

## 2. Deploy (and every update after)

From Git Bash on the laptop, in the repo root:

```bash
bash deploy/push.sh <public-ip>
```

It copies the code (git-tracked and new files, never git-ignored ones such as `.env`), then on the server it installs Docker, adds 2 GB of swap, creates `~/simmmer/.env` with new secrets, starts the stack and creates the tables. The first run takes about 10 minutes.

Other providers: `bash deploy/push.sh <ip> ubuntu` (their default user is usually `ubuntu`).

## After the first deploy

Log in with `ssh -i ~/.ssh/simmmer_server azureuser@<ip>`, then:

- **Back up the contact key:** `grep CONTACT_KEY ~/simmmer/.env`. Keep it somewhere safe outside the server; without it, stored phone numbers cannot be read.
- **Team token:** `grep SIMMMER_ADMIN_TOKEN ~/simmmer/.env`. Open `/admin` and use it once to create your owner account, then add your team there. Keep it private: it can also reset an owner's password.
- **CLI commands** (add sites, devices, contacts): `cd ~/simmmer && sudo docker compose exec api simmmer add-site ...`
- **Logs:** `cd ~/simmmer && sudo docker compose logs -f api worker`
- **Team alerts:** set `SIMMMER_ALERT_WEBHOOK_URL` in `~/simmmer/.env`, then `sudo docker compose up -d`.
- **Credit:** check the remaining balance at [microsoftazuresponsorships.com/balance](https://www.microsoftazuresponsorships.com/balance). Stopping (deallocating) the VM stops compute charges, but loggers cannot upload while it is off.
