# Deploying osbench.tapstate.com

One EC2 instance runs everything: the bank's six systems and the Tapstate view (from
agent-state-bench's stack), the change generator, the demo server, the Python sandbox containers,
and Caddy for HTTPS. Nothing here creates AWS resources by itself; each step that costs money or
changes DNS is marked, and needs an explicit go-ahead.

## What it costs

| Item | Choice | Approx. monthly |
| --- | --- | --- |
| EC2 instance | `t3.xlarge` (4 vCPU, 16 GB), ap-southeast-1, on demand, T3 Unlimited | ~$155, plus CPU credit surplus if it runs hot for long |
| Disk | 60 GB gp3 | ~$6 |
| Elastic IP | attached to the instance | ~$4 |
| Bedrock | capped by the app at $30/day, alarm at $24 and $30 | up to ~$900 at the cap, far less in practice |
| AWS Budgets, Caddy certificates | | free |

## Steps

1. **Instance role (IAM).** Create a role for EC2 with `iam-bedrock-policy.json` (invoke Nova Pro
   and Nova Lite through their APAC profiles and Kimi K3, the default model, through its global
   profile; nothing else) and attach it as the instance profile. No access key is stored on the
   machine. _Free; needs the go-ahead with step 2._
2. **Instance.** Launch Ubuntu 24.04 `t3.xlarge` in ap-southeast-1 with a 60 GB gp3 disk, T3
   Unlimited and an Elastic IP. Security group: 80 and 443 from anywhere, 22 from the operator only
   (an address, or the security group of a jump host). The databases listen on 127.0.0.1 only.
   _Paid: needs the go-ahead._
3. **Bank stack.** Copy agent-state-bench's `projects/banking-state-bench/stack/docker-compose.yml`,
   `bank-stack.override.yml` from this folder, and the unpacked Tapstate 0.8.0 release (its
   `connectors` folder) into `/opt/bank`. Create `/opt/bank/mongo-keyfile`
   (`openssl rand -base64 756`, owner 999, mode 400). It runs:

   | Service | Image | Listens on |
   | --- | --- | --- |
   | mongo | mongo:7.0, replica set rs0, 2 GB cache, authorization on | 127.0.0.1:27017 |
   | postgres | postgres:16, `wal_level=logical` | 127.0.0.1:55432 (`bank_cbs`, `banksrc`) |
   | server | ghcr.io/tapstate/tapstate:0.8.0, installation mode | 127.0.0.1:18080 |

   In order:

   1. Start MongoDB once without `--auth` (or before the keyfile is mounted), and create the users:
      `admin` (root), `tapstate` (`readWriteAnyDatabase`, `clusterMonitor`), and the agents' and
      generator's users (`mongo-readonly.js`; the generator's `OSB_VIEW_URI` user needs read on
      `views` and readWrite on `bank_warehouse`). Then start it with the override.
   2. Tapstate 0.8.0 has no bootstrap call any more: `/auth/bootstrap` refuses anything but a
      loopback caller inside the container. Initialize the installation once with the server
      stopped: `docker compose ... run --rm --no-deps --entrypoint java server -jar
      /opt/tapstate/tapstate.jar installation --initialize
      --tapstate.installation.directory=/var/lib/tapstate/installation`, then start it.
   3. Open the management page named by `managementUrl` in the installation's `stage.json`. It
      listens on 127.0.0.1 inside the container and checks the Host header, so reach it with a
      socat container in the server's network namespace plus an SSH tunnel that keeps the same
      port number on your side. Enter
      `mongodb://tapstate:...@mongo:27017/?authSource=admin&directConnection=true`, keep
      `tapstate_config` and `tapstate_cache`, and set the views database to **`views`** (the agents
      read `views.bank_customer`).
   4. Restart the server, run the same command with `installation --authorize`, open the (new)
      management port again, and create the first administrator.
   5. Load `bank_cbs` and `banksrc` (`dab/load_bank_to_postgres.py`, or a dump of another host's
      copy, including the `osb_baseline` schema), and `CREATE PUBLICATION dbz_publication FOR ALL
      TABLES` on `banksrc`. Change the `postgres` password and use it in the six source files.
   6. Apply agent-state-bench's `dab/tapstate` (sources and `bank_customer_state`), run
      `discover-schema` on each source, apply again, and start the pipeline. On 0.8.0 the view takes
      about 20 minutes to fill on this instance, and the apply may warn
      `control.schema-derivation-incomplete ... io.workload-claim-fenced`; the view still comes out
      right.
   7. Build or copy the `python-data:3.12` sandbox image (`stack/python-data.Dockerfile`), and
      create the read-only Postgres users (`banksrc-roles.sql`, `postgres-readonly.sql`).
4. **Demo.** `sudo ./setup.sh`, then put the read-only users' passwords in
   `/etc/osbench/osbench.env` and `systemctl restart osbench`. The server refuses to run agent
   queries as a Postgres superuser. For live data, write `/etc/osbench/generator.env` and
   `systemctl enable --now osbench-generator` only after the view is complete: the generator's
   first nightly job waits 600 seconds for the view to match the sources and skips the warehouse
   load if it does not (restart the generator once the view is built).
5. **Budget alarm.** `ALERT_EMAIL=... ./aws-budget.sh` creates a daily AWS Budgets alarm on Bedrock
   spend at 80% and 100% of $30. _Free; needs the go-ahead because it changes the account._
6. **DNS.** Point `osbench.tapstate.com` (an A record) at the Elastic IP. Caddy fetches the
   certificate on the first request. _Needs the go-ahead: this makes the site public._ If Caddy
   tried before the record existed, `systemctl restart caddy` to retry without its backoff.
7. **Check.** `curl https://osbench.tapstate.com/api/health`, run one live question, and confirm
   `/api/status` shows the budget going down.

## Turning live runs off

Set `OSB_LIVE=off` in `/etc/osbench/osbench.env` and restart: replays keep working. The app's
own cap stops live runs at $30 of estimated spend per UTC day; the AWS alarm is the backstop.

## Security notes

- The agents' SQL runs as read-only users. A Postgres superuser could run shell commands with
  `COPY ... TO PROGRAM` even in a read-only session, so the server refuses one unless
  `OSB_ALLOW_PG_SUPERUSER=1` (private test machines only).
- `statement_timeout` is set to 20 seconds, but the agent can change it in its own session, so it
  is advisory; the agent's overall 120-second limit still applies.
- SQLite connections cannot `ATTACH` other files; DuckDB connections cannot read or write files
  outside their database or load extensions; MongoDB queries with `$out`, `$merge`, `$where`,
  `$function` or `$accumulator` are refused.
- Agent-written Python runs in a fresh container per call: no network, 1 CPU, 512 MB, 128
  processes, read-only root, an unprivileged user, no capabilities, 30 seconds.
- The service user is in the `docker` group to start those containers, which is root-equivalent on
  the host. Keep SSH closed to everyone but the operator.
- Visitors are counted by a salted daily hash of their address; addresses are not stored.
