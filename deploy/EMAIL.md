# The e-mail gate on osbench.tapstate.com

After a visitor has run 3 questions (live, instant replay or their own), the server refuses further
runs until they give an e-mail address in a popup. The count is kept on the server
([`gate.py`](../server/osbench/gate.py)). Verified visitors get `OSB_RUNS_PER_VERIFIED` live runs a
day (default 20) instead of `OSB_RUNS_PER_VISITOR`.

## Now: no mail, addresses logged to a file

With `OSB_MAIL` unset (the default), nothing is mailed. Each address is appended as one JSON line to
`OSB_EMAIL_LOG` (default `/opt/osbench/server/var/emails.log`), with the time, the number of
questions run, the page language and the notice meant for `OSB_NOTIFY_EMAIL`. The visitor continues
at once. To see who is testing:

```sh
tail -f /opt/osbench/server/var/emails.log
```

## Later: verify addresses with a mailed code (Amazon SES)

Set `OSB_MAIL=ses` and the popup gets a second screen: the server mails a 6-digit code from
`no-reply@osbench.tapstate.com`, the visitor enters it, and tj@tapdata.io is mailed a notice. These
steps set that up.

### Steps

1. **SES identity.** `./ses-setup.sh` creates the `osbench.tapstate.com` identity with Easy DKIM and
   the `mail.osbench.tapstate.com` MAIL FROM domain, and prints the DNS records. _Free; changes the
   account, so it needs the go-ahead._
2. **DNS at GoDaddy.** Add the three DKIM CNAMEs, the MX and the SPF TXT record it prints. SES
   verifies the domain within about an hour; `./ses-setup.sh --status` shows where it stands.
3. **Production access.** A new SES account is in the sandbox and mails only verified addresses.
   Request production access in the SES console. AWS usually answers within a day. Until then, to
   test, verify individual addresses (`aws sesv2 create-email-identity --email-identity you@...`);
   in the sandbox SES also checks the instance role against each recipient's identity, so for that
   test widen the policy's resource to `identity/*` (the `FromAddress` condition still applies).
4. **Instance role.** Add `iam-ses-policy.json` to the instance role, next to the Bedrock policy. It
   allows sending only from `@osbench.tapstate.com`.
5. **Turn it on.** In `/etc/osbench/osbench.env` set the lines below, then
   `systemctl restart osbench`:

   ```sh
   OSB_MAIL=ses
   OSB_MAIL_FROM="OSBench <no-reply@osbench.tapstate.com>"
   OSB_NOTIFY_EMAIL=tj@tapdata.io
   OSB_VISITOR_SALT=<a fixed random string>   # keeps the per-address count across restarts
   ```

6. **Check.** In a private window, run 3 questions; the 4th opens the popup. Enter an address, enter
   the code from the mail, and the 4th run starts. tj@tapdata.io gets the notice.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `OSB_MAIL` | unset (no mail, addresses go to `OSB_EMAIL_LOG`) | `ses` to verify with a mailed code, or `log` for development (the code is written to the server log) |
| `OSB_EMAIL_LOG` | `server/var/emails.log` | where addresses are recorded while no mail is sent |
| `OSB_MAIL_FROM` | | the sender, an address at the verified SES domain |
| `OSB_MAIL_REGION` | `AWS_REGION` | the SES region |
| `OSB_NOTIFY_EMAIL` | unset | who is told about each tester |
| `OSB_EMAIL_GATE_AFTER` | 3 | questions before the gate; 0 turns it off |
| `OSB_RUNS_PER_VERIFIED` | 20 | live runs a day for a verified visitor |
| `OSB_GATE_DB` | `server/var/gate.db` | run counts, codes (hashed) and verified addresses |

## Privacy

The gate stores the addresses visitors give, because knowing who tests the demo is its purpose. Codes are
stored only as salted hashes. Runs are counted by a random cookie and by a salted hash of the
visitor's address; the address itself is not stored.
