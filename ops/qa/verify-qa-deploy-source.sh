#!/usr/bin/env bash
# Static guard used by PR CI whenever QA deployment source changes.
set -Eeuo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
repo_root="$(cd -- "$script_dir/../.." && pwd -P)"
cd "$repo_root"

for script in \
    ops/qa/baseer-qa-approve-release \
    ops/qa/baseer-qa-deploy \
    ops/production/baseer-production-approve-release \
    ops/production/baseer-production-deploy \
    ops/qa/baseer-qa-release-poller \
    ops/qa/install-qa-release-poller.sh \
    ops/qa/test-qa-deploy-guard.sh; do
    bash -n "$script"
done

bash ops/qa/test-qa-deploy-guard.sh
python3 -c 'from pathlib import Path; path = Path("ops/shared/heritage-retirement.py"); compile(path.read_bytes(), str(path), "exec")'
python3 -c 'from pathlib import Path; path = Path("ops/shared/dashboard2-retirement.py"); compile(path.read_bytes(), str(path), "exec")'
python3 -c 'from pathlib import Path; path = Path("ops/shared/bwork-retirement.py"); compile(path.read_bytes(), str(path), "exec")'
python3 -c 'from pathlib import Path; path = Path("ops/shared/spreadsheet_plus-retirement.py"); compile(path.read_bytes(), str(path), "exec")'
python3 -c 'from pathlib import Path; path = Path("ops/shared/legacy_reports-retirement.py"); compile(path.read_bytes(), str(path), "exec")'
python3 -c 'from pathlib import Path; path = Path("ops/shared/aged_receivable-retirement.py"); compile(path.read_bytes(), str(path), "exec")'
python3 -c 'from pathlib import Path; path = Path("ops/shared/general_ledger-retirement.py"); compile(path.read_bytes(), str(path), "exec")'

for policy in ops/qa/release-policies/*.env; do
    [ -f "$policy" ] || continue
    awk -F= '
        BEGIN { release=commit=modules=third_party=retirement=dashboard2_retirement=bwork_retirement=spreadsheet_plus_retirement=legacy_reports_retirement=aged_receivable_retirement=general_ledger_retirement=0; valid=1; custom=""; external="" }
        /^[[:space:]]*($|#)/ { next }
        NF != 2 { valid=0; next }
        $1 == "RELEASE_ID" { release++; release_id=$2; if ($2 !~ /^[a-z0-9][a-z0-9-]{2,63}$/) valid=0; next }
        $1 == "COMMIT" { commit++; if ($2 !~ /^[a-f0-9]{40}$/) valid=0; next }
        $1 == "MODULES" {
            modules++
            custom=$2
            if (custom != "") {
                if (custom !~ /^(baseer|abroj)_[a-z0-9_]+(,(baseer|abroj)_[a-z0-9_]+)*$/) { valid=0; next }
                count=split(custom, values, ",")
                for (item = 1; item <= count; item++) {
                    if (seen[values[item]]++) valid=0
                }
            }
            next
        }
        $1 == "THIRD_PARTY_MODULES" {
            third_party++
            external=$2
            if (external != "eh_account_dynamic_reports" && external != "dms") valid=0
            next
        }
        $1 == "HERITAGE_RETIREMENT" { retirement++; if ($2 != "1") valid=0; next }
        $1 == "DASHBOARD2_RETIREMENT" { dashboard2_retirement++; if ($2 != "1") valid=0; next }
        $1 == "BWORK_RETIREMENT" { bwork_retirement++; if ($2 != "1") valid=0; next }
        $1 == "SPREADSHEET_PLUS_RETIREMENT" { spreadsheet_plus_retirement++; if ($2 != "1") valid=0; next }
        $1 == "LEGACY_REPORTS_RETIREMENT" { legacy_reports_retirement++; if ($2 != "1") valid=0; next }
        $1 == "AGED_RECEIVABLE_RETIREMENT" { aged_receivable_retirement++; if ($2 != "1") valid=0; next }
        $1 == "GENERAL_LEDGER_RETIREMENT" { general_ledger_retirement++; if ($2 != "1") valid=0; next }
        { valid=0 }
        END {
            if (release_id == "baseer-heritage-retirement-qa") {
                if (retirement != 1 || custom != "baseer_cash_report" || third_party != 0) valid=0
            } else if (retirement != 0) valid=0
            if (release_id == "baseer-dashboard2-retirement-qa") {
                if (dashboard2_retirement != 1 || custom != "baseer_financial_dashboard,baseer_pos_summary" || third_party != 0) valid=0
            } else if (dashboard2_retirement != 0) valid=0
            if (release_id == "baseer-bwork-retirement-qa") {
                if (bwork_retirement != 1 || custom != "baseer_procurement_requests,baseer_access_roles" || third_party != 0) valid=0
            } else if (bwork_retirement != 0) valid=0
            if (release_id == "baseer-spreadsheet-plus-retirement-qa") {
                if (spreadsheet_plus_retirement != 1 || custom != "baseer_financial_dashboard" || third_party != 0) valid=0
            } else if (spreadsheet_plus_retirement != 0) valid=0
            if (release_id == "baseer-legacy-reports-retirement-qa") {
                if (legacy_reports_retirement != 1 || custom != "baseer_report_engine" || third_party != 0) valid=0
            } else if (legacy_reports_retirement != 0) valid=0
            if (release_id == "baseer-aged-receivable-retirement-qa") {
                if (aged_receivable_retirement != 1 || custom != "baseer_report_engine,baseer_reports_menu" || third_party != 0) valid=0
            } else if (aged_receivable_retirement != 0) valid=0
            if (release_id == "baseer-general-ledger-retirement-qa") {
                if (general_ledger_retirement != 1 || custom != "baseer_report_engine,baseer_reports_menu" || third_party != 0) valid=0
            } else if (general_ledger_retirement != 0) valid=0
            exit !(valid && release == 1 && commit == 1 && modules == 1 && third_party <= 1 && (custom != "" || external != ""))
        }
    ' "$policy" || { printf 'invalid QA release policy: %s\n' "$policy" >&2; exit 1; }
done

for unit in ops/qa/systemd/*.service ops/qa/systemd/*.timer; do
    [ -f "$unit" ] || continue
    grep -Fqx '[Unit]' "$unit" || { printf 'invalid systemd unit: %s\n' "$unit" >&2; exit 1; }
done

grep -Fqx 'ReadWritePaths=/srv/baseer-qa /etc/baseer-qa/release-policies /var/lock' \
    ops/qa/systemd/baseer-qa-release-poller.service || {
    printf 'QA poller must permit only its release-policy directory under /etc\n' >&2
    exit 1
}

printf 'QA_DEPLOY_SOURCE=PASS\n'
