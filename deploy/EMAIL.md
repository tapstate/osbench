# The e-mail gate on osbench.tapstate.com

After a visitor has run 5 questions (live, instant replay or their own), the server refuses further
runs until they verify an e-mail address: the page asks for the address, mails a 6-digit code, and
lets them continue once the code is entered. Each time a code is sent, a notice with the address
(not the code) goes to `OSB_NOTIFY_EMAIL`. The count is kept on the server
([`gate.py`](../server/osbench/gate.py)). Verified visitors get `OSB_RUNS_PER_VERIFIED` live runs a
day (default 20) instead of `OSB_RUNS_PER_VISITOR`.

Mail goes out through Amazon SES in ap-southeast-1, from `no-reply@osbench.tapstate.com`. Until
the steps below are done, leave `OSB_MAIL` unset: the gate is then off and the site works as before.

## Steps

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

6. **Check.** In a private window, run 5 questions; the 6th opens the popup. Enter an address, enter
   the code from the mail, and the 6th run starts. tj@tapdata.io gets the notice.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `OSB_MAIL` | unset (gate off) | `ses`, or `log` for development (the code is written to the server log) |
| `OSB_MAIL_FROM` | | the sender, an address at the verified SES domain |
| `OSB_MAIL_REGION` | `AWS_REGION` | the SES region |
| `OSB_NOTIFY_EMAIL` | unset | who is told about each tester |
| `OSB_EMAIL_GATE_AFTER` | 5 | questions before the gate; 0 turns it off |
| `OSB_RUNS_PER_VERIFIED` | 20 | live runs a day for a verified visitor |
| `OSB_GATE_DB` | `server/var/gate.db` | run counts, codes (hashed) and verified addresses |

## Privacy

The gate stores verified addresses, because knowing who tests the demo is its purpose. Codes are
stored only as salted hashes. Runs are counted by a random cookie and by a salted hash of the
visitor's address; the address itself is not stored.
