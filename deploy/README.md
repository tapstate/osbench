# Deploying osbench.tapstate.com

One EC2 instance runs everything: the bank's six systems and the Tapstate view (from
agent-state-bench's stack), the change generator, the demo server, the Python sandbox containers,
and Caddy for HTTPS. Nothing here creates AWS resources by itself; each step that costs money or
changes DNS is marked, and needs an explicit go-ahead.

## What it costs

| Item | Choice | Approx. monthly |
| --- | --- | --- |
| EC2 instance | `t3.large` (2 vCPU, 8 GB), ap-southeast-1, on demand | ~$75 |
| Disk | 40 GB gp3 | ~$4 |
| Elastic IP | attached to the instance | ~$4 |
| Bedrock | capped by the app at $30/day, alarm at $24 and $30 | up to ~$900 at the cap, far less in practice |
| AWS Budgets, Caddy certificates | | free |

## Steps

1. **Instance role (IAM).** Create a role for EC2 with `iam-bedrock-policy.json` (invoke Nova Pro
   and Nova Lite through their APAC profiles, nothing else) and attach it as the instance profile.
   No access key is stored on the machine. _Free; needs the go-ahead with step 2._
2. **Instance.** Launch Ubuntu 24.04 `t3.large` in ap-southeast-1 with a 40 GB gp3 disk and an
   Elastic IP. Security group: 80 and 443 from anywhere, 22 from the operator's address only. The
   databases listen on 127.0.0.1 only. _Paid: needs the go-ahead._
3. **Bank stack.** From agent-state-bench's `projects/banking-state-bench/stack`, with the settings
   in `projects/banking-state-bench/env.sh`, start the compose project as box-1 runs it:
   `docker compose -p bank-bench -f docker-compose.yml -f <compose override> up -d`. It runs:

   | Service | Image | Listens on |
   | --- | --- | --- |
   | mongo | mongo:7.0, replica set rs0 | 127.0.0.1:27017 |
   | postgres | postgres:16, `wal_level=logical` | 127.0.0.1:55432 (`bank_cbs`, `banksrc`) |
   | server | ghcr.io/tapstate/tapstate:0.8.0 | 127.0.0.1:18080 |
   | bootstrap | (one-shot) | creates the first Tapstate admin |

   Do not start the stack's `tls-gateway` service on the public host: Caddy serves HTTPS here, and
   nothing but 80 and 443 should be reachable. Copy the four SQLite and DuckDB files into
   `/opt/bank/bank-data`, load `banksrc` (`dab/load_bank_to_postgres.py`), apply the Tapstate
   sources and the `bank_customer_state` pipeline, and start it. Build the `python-data:3.12`
   sandbox image from `stack/python-data.Dockerfile`. Then create the read-only users:
   `postgres-readonly.sql` for each Postgres database the agents read, and `mongo-readonly.js` with
   MongoDB authorization on.
4. **Demo.** `sudo ./setup.sh`, then put the read-only users' passwords in
   `/etc/osbench/osbench.env` and `systemctl restart osbench`. The server refuses to run agent
   queries as a Postgres superuser.
5. **Budget alarm.** `ALERT_EMAIL=... ./aws-budget.sh` creates a daily AWS Budgets alarm on Bedrock
   spend at 80% and 100% of $30. _Free; needs the go-ahead because it changes the account._
6. **DNS.** Point `osbench.tapstate.com` (an A record) at the Elastic IP. Caddy fetches the
   certificate on the first request. _Needs the go-ahead: this makes the site public._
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
