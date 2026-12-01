#!/usr/bin/env bash
# Sets up Amazon SES for the e-mail gate (server/osbench/gate.py): a domain identity for
# osbench.tapstate.com with Easy DKIM and a custom MAIL FROM domain, and prints the DNS records to add
# at the domain's DNS host (GoDaddy). Free. Run once, with the account's admin credentials:
#   ./ses-setup.sh            # create the identity and print the records
#   ./ses-setup.sh --status   # check verification and whether the account is still in the SES sandbox
set -euo pipefail
DOMAIN=${DOMAIN:-osbench.tapstate.com}
REGION=${AWS_REGION:-ap-southeast-1}
MAIL_FROM=${MAIL_FROM:-mail.$DOMAIN}
ses() { aws sesv2 --region "$REGION" "$@"; }

if [[ "${1:-}" != "--status" ]]; then
  ses create-email-identity --email-identity "$DOMAIN" >/dev/null 2>&1 || echo "(identity $DOMAIN already exists)"
  ses put-email-identity-mail-from-attributes --email-identity "$DOMAIN" \
    --mail-from-domain "$MAIL_FROM" --behavior-on-mx-failure USE_DEFAULT_VALUE
fi

echo
echo "DNS records to add for $DOMAIN (GoDaddy: the zone tapstate.com, so drop the trailing .tapstate.com from each name):"
for t in $(ses get-email-identity --email-identity "$DOMAIN" --query 'DkimAttributes.Tokens' --output text); do
  echo "  CNAME  ${t}._domainkey.$DOMAIN  ->  ${t}.dkim.amazonses.com"
done
echo "  MX     $MAIL_FROM  ->  10 feedback-smtp.$REGION.amazonses.com"
echo "  TXT    $MAIL_FROM  ->  \"v=spf1 include:amazonses.com ~all\""
echo "  TXT    _dmarc.$DOMAIN  ->  \"v=DMARC1; p=none;\"   (skip if tapstate.com already has a DMARC record you want to inherit)"
echo
ses get-email-identity --email-identity "$DOMAIN" \
  --query '{verified: VerifiedForSendingStatus, dkim: DkimAttributes.Status, mail_from: MailFromAttributes.MailFromDomainStatus}'
ses get-account --query '{production_access: ProductionAccessEnabled, sending: SendingEnabled, quota: SendQuota}'
echo "While production_access is false (the SES sandbox), mail goes only to verified addresses. Ask for"
echo "production access in the SES console (Account dashboard > Request production access): transactional,"
echo "website https://osbench.tapstate.com, verification codes for demo visitors."
