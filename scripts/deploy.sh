#!/usr/bin/env bash
# Build the agent image in ACR, roll it out to the production Container App, verify the new
# revision is healthy (rolling back automatically if not), and rebuild the M365 app package.
#
#   scripts/deploy.sh            # build + deploy + verify + package
#   scripts/deploy.sh --package  # only rebuild hosts/m365/interview-scheduling-agent.zip
#
# Prerequisites: `az login`, and JIT elevation active for the "OCTO - MADE Explorations"
# subscription (without it the registry is invisible and builds fail with 401 / "not found").
set -euo pipefail
cd "$(dirname "$0")/.."

SUBSCRIPTION=8a673afb-d858-4a97-a490-2625396d1484
RG=rg-scheduling-agent
ACR=acrschedulingagent
APP=interview-scheduling-agent
REPO=scheduling-agent
PKG_DIR=agent/src/scheduling_agent/hosts/m365

# Settings production must always have. Applied on every deploy so they can't drift.
#   AUTHTYPE: the bot identity is a user-assigned managed identity (mi-scheduling-bot); without this
#   the Agents SDK defaults to client-secret auth and cannot send replies.
#   WORKIQ handler: sign-in used when SCHEDULING_PROVIDER=workiq (bot OAuth connection "workiq",
#   created by scripts/setup-graph-oauth.sh --workiq). SCHEDULING_PROVIDER itself is left as configured.
REQUIRED_ENV=(
  CONNECTIONS__SERVICE_CONNECTION__SETTINGS__AUTHTYPE=UserManagedIdentity
  AGENTAPPLICATION__USERAUTHORIZATION__HANDLERS__WORKIQ__SETTINGS__AZUREBOTOAUTHCONNECTIONNAME=workiq
)

export MSYS_NO_PATHCONV=1         # stop Git Bash rewriting /subscriptions/... resource IDs

export AZURE_CORE_ONLY_SHOW_ERRORS=1

package() {
  local version
  version=$(python -c "import json;print(json.load(open('$PKG_DIR/appPackage/manifest.json'))['version'])")
  (cd "$PKG_DIR/appPackage" && python -c "
import zipfile
with zipfile.ZipFile('../interview-scheduling-agent.zip', 'w', zipfile.ZIP_DEFLATED) as z:
    for f in ('manifest.json', 'color.png', 'outline.png'):
        z.write(f)")
  echo "Packaged $PKG_DIR/interview-scheduling-agent.zip (manifest version $version)."
  echo "Bump \"version\" in appPackage/manifest.json whenever the manifest changes, or M365 rejects the update."
}

if [[ "${1:-}" == "--package" ]]; then package; exit 0; fi

az account set --subscription "$SUBSCRIPTION"
if ! az acr show -n "$ACR" -g "$RG" --query name -o tsv >/dev/null 2>&1; then
  echo "Cannot see registry $ACR. Run 'az login' and activate JIT for the subscription, then retry." >&2
  exit 1
fi

TAG=$(git rev-parse --short HEAD)
if [[ -n "$(git status --porcelain -- agent Dockerfile .dockerignore)" ]]; then
  TAG="$TAG-dirty-$(date -u +%Y%m%d%H%M%S)"
fi
IMAGE="$ACR.azurecr.io/$REPO:$TAG"
PREVIOUS_IMAGE=$(az containerapp show -n "$APP" -g "$RG" --query "properties.template.containers[0].image" -o tsv | tr -d '\r')
echo "Current: $PREVIOUS_IMAGE"
echo "Deploying: $IMAGE"

# --no-logs: streaming build logs crashes the az CLI on Windows consoles (cp1252 UnicodeEncodeError),
# so queue the build and poll its status instead.
RUN_ID=$(az acr build --registry "$ACR" --image "$REPO:$TAG" --image "$REPO:latest" --no-logs . --query runId -o tsv | tr -d '\r')
echo "ACR build $RUN_ID queued; waiting..."
status=""
for _ in $(seq 1 60); do   # ~15 minutes
  status=$(az acr task show-run -r "$ACR" --run-id "$RUN_ID" --query status -o tsv 2>/dev/null | tr -d '\r') || status="pending"
  case "$status" in Succeeded|Failed|Canceled|Error|Timeout) break ;; esac
  sleep 15
done
if [[ "$status" != "Succeeded" ]]; then
  echo "ACR build $RUN_ID ended with status '$status'. Logs: az acr task logs -r $ACR --run-id $RUN_ID" >&2
  exit 1
fi
az acr repository show --name "$ACR" --image "$REPO:$TAG" -o none   # fail fast if the push didn't land

REVISION=$(az containerapp update -n "$APP" -g "$RG" --image "$IMAGE" \
  --set-env-vars "${REQUIRED_ENV[@]}" --query "properties.latestRevisionName" -o tsv | tr -d '\r')
echo "Created revision $REVISION; waiting for it to become healthy..."

state=""
for _ in $(seq 1 40); do   # ~10 minutes
  # States are null while the revision provisions; tolerate that (and transient API errors) and keep polling.
  state=$(az containerapp revision show -n "$APP" -g "$RG" --revision "$REVISION" \
    --query "[properties.healthState, properties.runningState]" -o tsv 2>/dev/null | tr -d '\r' | paste -sd/ -) || state="pending"
  case "$state" in
    Healthy/*) break ;;
    */ActivationFailed|*/Failed|Unhealthy/Degraded) break ;;
  esac
  sleep 15
done

if [[ "$state" != Healthy/* ]]; then
  echo "Revision $REVISION did not become healthy ($state). Recent logs:" >&2
  az containerapp logs show -n "$APP" -g "$RG" --revision "$REVISION" --tail 40 --type console >&2 || true
  echo "Rolling back to $PREVIOUS_IMAGE..." >&2
  az containerapp update -n "$APP" -g "$RG" --image "$PREVIOUS_IMAGE" -o none
  exit 1
fi

FQDN=$(az containerapp show -n "$APP" -g "$RG" --query "properties.configuration.ingress.fqdn" -o tsv | tr -d '\r')
# (No `-o /dev/null`: with MSYS_NO_PATHCONV set, Windows curl.exe can't open it and exits 23.)
code=$(curl -s -w "\n%{http_code}" -X POST "https://$FQDN/api/messages" -H "Content-Type: application/json" -d '{}' | tail -n1)
if [[ "$code" != "401" ]]; then   # unauthenticated POST must be rejected by the JWT middleware
  echo "Unexpected HTTP $code from https://$FQDN/api/messages (expected 401)." >&2
  exit 1
fi
echo "Revision $REVISION is healthy and serving https://$FQDN/api/messages"

package
