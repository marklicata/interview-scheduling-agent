#!/usr/bin/env bash
# One-time (idempotent) setup of the delegated sign-in the agent uses to act as the recruiter.
# No client secret: the Entra app trusts the Bot Service token store through a federated identity
# credential, and the bot's OAuth connection uses "AAD v2 with Federated Credentials".
#
#   scripts/setup-graph-oauth.sh            connection "graph":  interview-schedule-bot + Graph Calendars/Mail scopes
#   scripts/setup-graph-oauth.sh --workiq   connection "workiq": WorkIQAgent.Ask on an app that already has admin
#                                           consent for it. Defaults to the Nexus app until interview-schedule-bot
#                                           is approved; then: WORKIQ_APP=aaa033f3-1b38-44ba-bf44-7b09e2941103 and re-run.
#
#   1. Entra app: append the Bot Service redirect URI (+ Graph permissions in graph mode; workiq mode never
#      changes the app's API permissions)
#   2. Federated credential on that app for the Bot Service token store
#   3. OAuth connection on the Azure Bot (name must match env
#      AGENTAPPLICATION__USERAUTHORIZATION__HANDLERS__<GRAPH|WORKIQ>__SETTINGS__AZUREBOTOAUTHCONNECTIONNAME)
#
# Ref: https://learn.microsoft.com/azure/bot-service/bot-builder-authentication-federated-credential
set -euo pipefail
export MSYS_NO_PATHCONV=1 AZURE_CORE_ONLY_SHOW_ERRORS=1

SUBSCRIPTION=8a673afb-d858-4a97-a490-2625396d1484
RG=rg-scheduling-agent
BOT=interview-scheduling-bot
TENANT=72f988bf-86f1-41af-91ab-2d7cd011db47
GRAPH=00000003-0000-0000-c000-000000000000
BOT_SERVICE_TOKEN_STORE=9ExAW52n_ky4ZiS_jhpJIQ   # base64url app id of the Bot Service token store
REDIRECT="https://token.botframework.com/.auth/web/redirect"

if [[ "${1:-}" == "--workiq" ]]; then
  CONNECTION=workiq
  OAUTH_APP=${WORKIQ_APP:-f87f1f37-53a2-4cde-9e82-d2450a3f04c8}   # "Nexus AI - Web/Core": tenant-wide consent for WorkIQAgent.Ask
  UNIQUE_ID=interview-scheduling-workiq
  SCOPES="openid profile offline_access api://workiq.svc.cloud.microsoft/WorkIQAgent.Ask"
  GRAPH_PERMISSIONS=0
else
  CONNECTION=graph
  OAUTH_APP=aaa033f3-1b38-44ba-bf44-7b09e2941103                   # "interview-schedule-bot" (single tenant)
  UNIQUE_ID=interview-scheduling-graph
  SCOPES="openid profile offline_access User.Read User.ReadBasic.All Calendars.ReadWrite Calendars.ReadWrite.Shared Mail.Send MailboxSettings.Read"
  GRAPH_PERMISSIONS=1
fi

strip() { tr -d '\r'; }
winpath() { cygpath -w "$1" 2>/dev/null || echo "$1"; }

az account set --subscription "$SUBSCRIPTION"

echo "1/3 Entra app $OAUTH_APP: Bot Service redirect URI"
mapfile -t redirects < <(az ad app show --id "$OAUTH_APP" --query "web.redirectUris[]" -o tsv | strip)
if [[ " ${redirects[*]} " != *" $REDIRECT "* ]]; then   # append; never drop the app's existing redirects
  az ad app update --id "$OAUTH_APP" --web-redirect-uris "${redirects[@]}" "$REDIRECT"
fi
if [[ "$GRAPH_PERMISSIONS" == 1 ]]; then
  echo "    + delegated Graph permissions"
  perms=""
  for s in $SCOPES; do
    id=$(az ad sp show --id "$GRAPH" --query "oauth2PermissionScopes[?value=='$s'].id | [0]" -o tsv | strip)
    perms+="$id=Scope "
  done
  # shellcheck disable=SC2086
  az ad app permission add --id "$OAUTH_APP" --api "$GRAPH" --api-permissions $perms
fi

echo "2/3 Federated credential for the Bot Service token store"
tenant_b64=$(python -c "import uuid,base64;print(base64.urlsafe_b64encode(uuid.UUID('$TENANT').bytes_le).decode().rstrip('='))")
subject="/eid1/c/pub/t/$tenant_b64/a/$BOT_SERVICE_TOKEN_STORE/$UNIQUE_ID"
if [[ -z "$(az ad app federated-credential list --id "$OAUTH_APP" --query "[?subject=='$subject'].name" -o tsv | strip)" ]]; then
  fic=$(mktemp)
  cat > "$fic" <<EOF
{"name": "interview-scheduling-bot-$CONNECTION",
 "issuer": "https://login.microsoftonline.com/$TENANT/v2.0",
 "subject": "$subject",
 "audiences": ["api://AzureADTokenExchange"],
 "description": "Azure Bot $BOT (rg $RG) OAuth connection '$CONNECTION'"}
EOF
  az ad app federated-credential create --id "$OAUTH_APP" --parameters "$(winpath "$fic")" -o none
  rm -f "$fic"
fi

echo "3/3 Bot OAuth connection '$CONNECTION'"
bot_id=$(az resource show -g "$RG" -n "$BOT" --resource-type Microsoft.BotService/botServices --query id -o tsv | strip)
body=$(mktemp)
cat > "$body" <<EOF
{"location": "global",
 "properties": {
   "serviceProviderId": "c00b44ab-5e16-c44c-af26-2fd5bc55eb18",
   "serviceProviderDisplayName": "AAD v2 with Federated Credentials",
   "clientId": "$OAUTH_APP",
   "scopes": "$SCOPES",
   "parameters": [
     {"key": "UniqueIdentifier", "value": "$UNIQUE_ID"},
     {"key": "TenantId", "value": "$TENANT"},
     {"key": "TokenExchangeUrl", "value": ""}
   ]}}
EOF
az rest --method put --url "https://management.azure.com$bot_id/connections/$CONNECTION?api-version=2022-09-15" \
  --body "@$(winpath "$body")" -o none
rm -f "$body"

echo
echo "Done. Verify: Azure portal > $BOT > Configuration > OAuth Connection Settings > $CONNECTION > Test Connection."
echo "If sign-in says admin approval is required, request admin consent for app $OAUTH_APP."
