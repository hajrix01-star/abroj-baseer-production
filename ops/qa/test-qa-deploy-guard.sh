#!/usr/bin/env bash
# Isolated function tests: no QA host, Docker daemon, or live database required.
set -Eeuo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
deploy="$script_dir/baseer-qa-deploy"
test_dir="$(mktemp -d)"

load_guard() {
    # Stop before the wrapper's first executable top-level statement.
    # shellcheck disable=SC1090
    source <(sed '/^require_root$/,$d' "$deploy")
}

stub_capacity() {
    release_apparent_bytes() { printf '100\n'; }
    release_entry_count() { printf '50\n'; }
    database_apparent_bytes() { printf '200\n'; }
    filestore_apparent_bytes() { printf '300\n'; }
    qa_available_bytes() { printf '2000000000\n'; }
    qa_available_inodes() { printf '10000\n'; }
}

expect_failed() {
    local name=$1 expected=$2
    shift 2
    if "$@" > "$test_dir/$name.log" 2>&1; then
        printf 'unexpected success: %s\n' "$name" >&2
        exit 1
    fi
    if [ -n "$expected" ]; then
        grep -Fq "$expected" "$test_dir/$name.log" || {
            printf 'wrong failure: %s\n' "$name" >&2
            sed -n '1,15p' "$test_dir/$name.log" >&2
            exit 1
        }
    fi
}

# Policy/path tests run only extracted functions; they never contact QA.
policy_case() (
    local wrapper=$1 external=$2 mode=${3:-valid}
    source <(sed '/^require_root$/,$d' "$script_dir/$wrapper")
    release_id=baseer-dms-test run_id=123
    local fixture="$test_dir/$wrapper-$mode-${external//\//_}.env"
    printf 'RELEASE_ID=%s\nCOMMIT=%040d\nMODULES=\nTHIRD_PARTY_MODULES=%s\n' "$release_id" 1 "$external" > "$fixture"
    if [ "$mode" = duplicate ]; then
        printf 'THIRD_PARTY_MODULES=dms\n' >> "$fixture"
    fi
    if [ "$wrapper" = baseer-qa-deploy ]; then
        POLICY_DIR="$test_dir/$wrapper-policy"
        mkdir -p "$POLICY_DIR"
        cp "$fixture" "$POLICY_DIR/$release_id.env"
        printf 'POLICY_REVISION=%040d\nAPPROVED_RUN_ID=123\n' 2 >> "$POLICY_DIR/$release_id.env"
        require_safe_file() { test -f "$1"; }
        load_policy
    else
        parse_policy "$fixture"
    fi
    case "$external" in
        dms) [ "$third_party_path" = third_party_addons/oca_dms_19/dms ] ;;
        eh_account_dynamic_reports) [ "$third_party_path" = third_party_addons/erp_heritage_19/eh_account_dynamic_reports ] ;;
        *) return 1 ;;
    esac
)

# A retirement policy must never be handled as an ordinary module upgrade.
retirement_policy_case() (
    local wrapper=$1 target=$2 marker=$3 modules=$4 extra=${5:-}
    local environment function_name
    environment=${wrapper#baseer-}
    environment=${environment%%-*}
    release_id=$target run_id=123
    POLICY_DIR="$(mktemp -d "$test_dir/retirement-policy.XXXXXXXX")"
    local fixture="$POLICY_DIR/$release_id.env"
    printf 'RELEASE_ID=%s\nCOMMIT=%040d\nMODULES=%s\n' "$release_id" 1 "$modules" > "$fixture"
    if [ -n "$marker" ]; then printf '%s\n' "$marker" >> "$fixture"; fi
    if [ -n "$extra" ]; then printf '%s\n' "$extra" >> "$fixture"; fi
    die() { printf '%s\n' "$*" >&2; exit 1; }
    require_safe_file() { test -f "$1"; }
    stat() { printf 'root:root:600\n'; }
    third_party_module_path() { printf 'test/%s\n' "$1"; }
    declare -A APPROVED_MODULE_SET=()
    if [[ "$wrapper" = *-deploy ]]; then
        printf 'POLICY_REVISION=%040d\nAPPROVED_RUN_ID=123\n' 2 >> "$fixture"
        function_name=load_policy
    else
        function_name=parse_policy
    fi
    source <(sed -n "/^$function_name() {/,/^}/p" "$script_dir/../$environment/$wrapper")
    "$function_name" "$fixture"
    case "$marker" in
        HERITAGE_RETIREMENT=1) [ "$heritage_retirement:$addon_retirement" = 1: ] ;;
        DASHBOARD2_RETIREMENT=1) [ "$heritage_retirement:$addon_retirement" = 0:dashboard2 ] ;;
        BWORK_RETIREMENT=1) [ "$heritage_retirement:$addon_retirement" = 0:bwork ] ;;
        SPREADSHEET_PLUS_RETIREMENT=1) [ "$heritage_retirement:$addon_retirement" = 0:spreadsheet_plus ] ;;
        LEGACY_REPORTS_RETIREMENT=1) [ "$heritage_retirement:$addon_retirement" = 0:legacy_reports ] ;;
        AGED_RECEIVABLE_RETIREMENT=1) [ "$heritage_retirement:$addon_retirement" = 0:aged_receivable ] ;;
        GENERAL_LEDGER_RETIREMENT=1) [ "$heritage_retirement:$addon_retirement" = 0:general_ledger ] ;;
        *) [ "$heritage_retirement:$addon_retirement" = 0: ] ;;
    esac
)

for environment in qa production; do
    target="baseer-heritage-retirement-${environment/production/prod}"
    for action in approve-release deploy; do
        wrapper="baseer-$environment-$action"
        retirement_policy_case "$wrapper" "$target" HERITAGE_RETIREMENT=1 baseer_cash_report
        retirement_policy_case "$wrapper" baseer-ordinary-test '' baseer_cash_report
        expect_failed "$wrapper-retire-missing" 'invalid Heritage retirement policy' \
            retirement_policy_case "$wrapper" "$target" '' baseer_cash_report
        expect_failed "$wrapper-retire-other-id" 'invalid Heritage retirement policy' \
            retirement_policy_case "$wrapper" baseer-other-test HERITAGE_RETIREMENT=1 baseer_cash_report
        expect_failed "$wrapper-retire-wrong-scope" 'invalid Heritage retirement policy' \
            retirement_policy_case "$wrapper" "$target" HERITAGE_RETIREMENT=1 baseer_cash_report,baseer_reports_menu
        expect_failed "$wrapper-retire-third-party" 'invalid Heritage retirement policy' \
            retirement_policy_case "$wrapper" "$target" HERITAGE_RETIREMENT=1 baseer_cash_report THIRD_PARTY_MODULES=eh_account_dynamic_reports
    done
done

addon_retirement_helper_case() (
    local wrapper=$1 mode=$2 addon_retirement=$3 environment=${1#baseer-}
    environment=${environment%%-*}
    source <(sed -n '/^require_addon_retirement_helper() {/,/^}/p' "$script_dir/../$environment/$wrapper")
    die() { printf '%s\n' "$*" >&2; exit 1; }
    git() {
        [ "$*" = "-C fixture ls-tree approved-commit -- ops/shared/$addon_retirement-retirement.py" ] || return 1
        [ "$mode" = missing ] || printf '%s blob fixture\tops/shared/%s-retirement.py\n' "$mode" "$addon_retirement"
    }
    require_addon_retirement_helper fixture approved-commit
)

for environment in qa production; do
    target="baseer-dashboard2-retirement-${environment/production/prod}"
    scope=baseer_financial_dashboard,baseer_pos_summary
    for action in approve-release deploy; do
        wrapper="baseer-$environment-$action"
        retirement_policy_case "$wrapper" "$target" DASHBOARD2_RETIREMENT=1 "$scope"
        expect_failed "$wrapper-dashboard2-missing" 'invalid Dashboard 2 retirement policy' \
            retirement_policy_case "$wrapper" "$target" '' "$scope"
        expect_failed "$wrapper-dashboard2-other-id" 'invalid Dashboard 2 retirement policy' \
            retirement_policy_case "$wrapper" baseer-other-test DASHBOARD2_RETIREMENT=1 "$scope"
        expect_failed "$wrapper-dashboard2-invalid-flag" 'invalid Dashboard 2 retirement policy' \
            retirement_policy_case "$wrapper" "$target" DASHBOARD2_RETIREMENT=0 "$scope"
        expect_failed "$wrapper-dashboard2-duplicate-flag" 'duplicate Dashboard 2 retirement policy' \
            retirement_policy_case "$wrapper" "$target" DASHBOARD2_RETIREMENT=1 "$scope" DASHBOARD2_RETIREMENT=1
        expect_failed "$wrapper-dashboard2-wrong-scope" 'invalid Dashboard 2 retirement policy' \
            retirement_policy_case "$wrapper" "$target" DASHBOARD2_RETIREMENT=1 "$scope,baseer_dashboard2"
        expect_failed "$wrapper-dashboard2-third-party" 'invalid Dashboard 2 retirement policy' \
            retirement_policy_case "$wrapper" "$target" DASHBOARD2_RETIREMENT=1 "$scope" THIRD_PARTY_MODULES=eh_account_dynamic_reports
        expect_failed "$wrapper-dashboard2-heritage-mode" 'invalid Dashboard 2 retirement policy' \
            retirement_policy_case "$wrapper" "baseer-heritage-retirement-${environment/production/prod}" \
                HERITAGE_RETIREMENT=1 baseer_cash_report DASHBOARD2_RETIREMENT=1
        if [ "$environment" = production ]; then
            expect_failed "$wrapper-dashboard2-zatca-mode" 'invalid Dashboard 2 retirement policy' \
                retirement_policy_case "$wrapper" baseer-zatca-test ZATCA_BOOTSTRAP_RECOMPUTE=1 \
                    baseer_zatca_pos_scope DASHBOARD2_RETIREMENT=1
        fi
        for family in dashboard2 bwork spreadsheet_plus legacy_reports aged_receivable general_ledger; do
            addon_retirement_helper_case "$wrapper" 100644 "$family"
            expect_failed "$wrapper-$family-missing-helper" 'addon retirement helper is missing or unsafe' \
                addon_retirement_helper_case "$wrapper" missing "$family"
            expect_failed "$wrapper-$family-symlink-helper" 'addon retirement helper is missing or unsafe' \
                addon_retirement_helper_case "$wrapper" 120000 "$family"
        done
        bwork_target="baseer-bwork-retirement-${environment/production/prod}"
        bwork_scope=baseer_procurement_requests,baseer_access_roles
        retirement_policy_case "$wrapper" "$bwork_target" BWORK_RETIREMENT=1 "$bwork_scope"
        expect_failed "$wrapper-bwork-wrong-release" 'invalid BWork retirement policy' \
            retirement_policy_case "$wrapper" baseer-other-test BWORK_RETIREMENT=1 "$bwork_scope"
        expect_failed "$wrapper-bwork-missing-flag" 'invalid BWork retirement policy' \
            retirement_policy_case "$wrapper" "$bwork_target" '' "$bwork_scope"
        expect_failed "$wrapper-bwork-wrong-scope" 'invalid BWork retirement policy' \
            retirement_policy_case "$wrapper" "$bwork_target" BWORK_RETIREMENT=1 baseer_bwork
        expect_failed "$wrapper-bwork-other-mode" 'invalid Dashboard 2 retirement policy' \
            retirement_policy_case "$wrapper" "$bwork_target" BWORK_RETIREMENT=1 "$bwork_scope" DASHBOARD2_RETIREMENT=1
        sheets_target="baseer-spreadsheet-plus-retirement-${environment/production/prod}"
        retirement_policy_case "$wrapper" "$sheets_target" SPREADSHEET_PLUS_RETIREMENT=1 baseer_financial_dashboard
        expect_failed "$wrapper-sheets-wrong-release" 'invalid Spreadsheet Plus retirement policy' \
            retirement_policy_case "$wrapper" baseer-other-test SPREADSHEET_PLUS_RETIREMENT=1 baseer_financial_dashboard
        expect_failed "$wrapper-sheets-missing-flag" 'invalid Spreadsheet Plus retirement policy' \
            retirement_policy_case "$wrapper" "$sheets_target" '' baseer_financial_dashboard
        expect_failed "$wrapper-sheets-wrong-scope" 'invalid Spreadsheet Plus retirement policy' \
            retirement_policy_case "$wrapper" "$sheets_target" SPREADSHEET_PLUS_RETIREMENT=1 baseer_spreadsheet_dashboards_plus
        expect_failed "$wrapper-sheets-other-mode" 'invalid Spreadsheet Plus retirement policy' \
            retirement_policy_case "$wrapper" "$bwork_target" BWORK_RETIREMENT=1 "$bwork_scope" SPREADSHEET_PLUS_RETIREMENT=1
        legacy_target="baseer-legacy-reports-retirement-${environment/production/prod}"
        retirement_policy_case "$wrapper" "$legacy_target" LEGACY_REPORTS_RETIREMENT=1 baseer_report_engine
        expect_failed "$wrapper-legacy-reports-wrong-release" 'invalid legacy report retirement policy' \
            retirement_policy_case "$wrapper" baseer-other-test LEGACY_REPORTS_RETIREMENT=1 baseer_report_engine
        expect_failed "$wrapper-legacy-reports-missing-flag" 'invalid legacy report retirement policy' \
            retirement_policy_case "$wrapper" "$legacy_target" '' baseer_report_engine
        expect_failed "$wrapper-legacy-reports-wrong-scope" 'invalid legacy report retirement policy' \
            retirement_policy_case "$wrapper" "$legacy_target" LEGACY_REPORTS_RETIREMENT=1 baseer_trial_balance_report
        expect_failed "$wrapper-legacy-reports-duplicate" 'duplicate legacy report retirement policy' \
            retirement_policy_case "$wrapper" "$legacy_target" LEGACY_REPORTS_RETIREMENT=1 baseer_report_engine LEGACY_REPORTS_RETIREMENT=1
        expect_failed "$wrapper-legacy-reports-other-mode" 'invalid legacy report retirement policy' \
            retirement_policy_case "$wrapper" "$sheets_target" SPREADSHEET_PLUS_RETIREMENT=1 baseer_financial_dashboard LEGACY_REPORTS_RETIREMENT=1
        ar_target="baseer-aged-receivable-retirement-${environment/production/prod}"
        ar_modules=baseer_report_engine,baseer_reports_menu
        retirement_policy_case "$wrapper" "$ar_target" AGED_RECEIVABLE_RETIREMENT=1 "$ar_modules"
        expect_failed "$wrapper-aged-receivable-wrong-release" 'invalid aged receivable retirement policy' \
            retirement_policy_case "$wrapper" baseer-other-test AGED_RECEIVABLE_RETIREMENT=1 "$ar_modules"
        expect_failed "$wrapper-aged-receivable-missing-flag" 'invalid aged receivable retirement policy' \
            retirement_policy_case "$wrapper" "$ar_target" '' "$ar_modules"
        expect_failed "$wrapper-aged-receivable-wrong-scope" 'invalid aged receivable retirement policy' \
            retirement_policy_case "$wrapper" "$ar_target" AGED_RECEIVABLE_RETIREMENT=1 baseer_aged_receivable_report
        expect_failed "$wrapper-aged-receivable-duplicate" 'duplicate aged receivable retirement policy' \
            retirement_policy_case "$wrapper" "$ar_target" AGED_RECEIVABLE_RETIREMENT=1 "$ar_modules" AGED_RECEIVABLE_RETIREMENT=1
        expect_failed "$wrapper-aged-receivable-other-mode" 'invalid aged receivable retirement policy' \
            retirement_policy_case "$wrapper" "$legacy_target" LEGACY_REPORTS_RETIREMENT=1 baseer_report_engine AGED_RECEIVABLE_RETIREMENT=1
        gl_target="baseer-general-ledger-retirement-${environment/production/prod}"
        retirement_policy_case "$wrapper" "$gl_target" GENERAL_LEDGER_RETIREMENT=1 "$ar_modules"
        expect_failed "$wrapper-general-ledger-wrong-release" 'invalid general ledger retirement policy' \
            retirement_policy_case "$wrapper" baseer-other-test GENERAL_LEDGER_RETIREMENT=1 "$ar_modules"
        expect_failed "$wrapper-general-ledger-missing-flag" 'invalid general ledger retirement policy' \
            retirement_policy_case "$wrapper" "$gl_target" '' "$ar_modules"
        expect_failed "$wrapper-general-ledger-wrong-scope" 'invalid general ledger retirement policy' \
            retirement_policy_case "$wrapper" "$gl_target" GENERAL_LEDGER_RETIREMENT=1 baseer_tax_report
        expect_failed "$wrapper-general-ledger-duplicate" 'duplicate general ledger retirement policy' \
            retirement_policy_case "$wrapper" "$gl_target" GENERAL_LEDGER_RETIREMENT=1 "$ar_modules" GENERAL_LEDGER_RETIREMENT=1
        expect_failed "$wrapper-general-ledger-other-mode" 'invalid general ledger retirement policy' \
            retirement_policy_case "$wrapper" "$ar_target" AGED_RECEIVABLE_RETIREMENT=1 "$ar_modules" GENERAL_LEDGER_RETIREMENT=1
    done
done

retirement_rollback_case() (
    local environment=$1 mode=$2 family=${3:-heritage}
    local fixture="$test_dir/$family-rollback-$1-$2"
    local wrapper="$script_dir/../$environment/baseer-$environment-deploy"
    source <(sed -n '/^stop_heritage_runner() {/,/^}/p; /^stop_addon_retirement_runner() {/,/^}/p; /^rollback() {/,/^}/p' "$wrapper")
    mkdir -p "$fixture"
    backup=$fixture
    old_release="$fixture/old"
    BASE=$fixture
    CURRENT="$BASE/current"
    run_id=123
    local runner_name="baseer-$family-retirement-${environment/production/prod}-$run_id"
    if [ "$family" = heritage ]; then
        heritage_container=$runner_name
        if [ "$mode" = after-restart ]; then heritage_admitted_traffic=1; fi
    else
        addon_retirement=$family
        addon_retirement_container=$runner_name
        if [ "$mode" = after-restart ]; then addon_retirement_admitted_traffic=1; fi
        if [ "$mode" = wrong-name ]; then addon_retirement_container="unrelated-$run_id"; fi
    fi
    service_quiesced=1 release_switched=1 database_mutated=1 ODOO_SERVICE=odoo target=primary
    compose=(mock_compose) compose_old=(mock_compose)
    mock_compose() { :; }
    compose_cmd() { :; }
    wait_for_login() { :; }
    start_qa_app() { :; }
    docker() {
        case "$1" in
            ps) [ "$*" = "ps -aq --filter name=^/$runner_name\$" ] || return 1
                if [ ! -f "$fixture/removed" ]; then printf 'fixture-runner\n'; fi ;;
            inspect) [ "$2" = -f ] && [ "$3" = "{{index .Config.Labels \"com.baseer.$family-retirement\"}}" ] \
                && [ "$4" = fixture-runner ] || return 1
                if [ "$mode" = unowned ]; then printf '999\n'; else printf '123\n'; fi ;;
            rm) [ "$2" = --force ] && [ "$3" = fixture-runner ] || return 1
                touch "$fixture/removed"
                printf 'runner-stopped\n' >> "$fixture/trace" ;;
            *) return 1 ;;
        esac
    }
    restore_pair() { printf 'restore\n' >> "$fixture/trace"; }
    rollback 143
)

for environment in qa production; do
    expect_failed "$environment-retire-interrupt" '' retirement_rollback_case "$environment" interrupted
    [ "$(cat "$test_dir/heritage-rollback-$environment-interrupted/trace")" = $'runner-stopped\nrestore' ]
    expect_failed "$environment-retire-unowned" 'ROLLBACK_FAILED' retirement_rollback_case "$environment" unowned
    ! test -e "$test_dir/heritage-rollback-$environment-unowned/trace"
    expect_failed "$environment-retire-after-restart" 'HERITAGE_POST_RESTART_CHECK_FAILED' \
        retirement_rollback_case "$environment" after-restart
    ! test -e "$test_dir/heritage-rollback-$environment-after-restart/trace"
    expect_failed "$environment-dashboard2-interrupt" '' retirement_rollback_case "$environment" interrupted dashboard2
    [ "$(cat "$test_dir/dashboard2-rollback-$environment-interrupted/trace")" = $'runner-stopped\nrestore' ]
    expect_failed "$environment-dashboard2-unowned" 'ROLLBACK_FAILED' retirement_rollback_case "$environment" unowned dashboard2
    ! test -e "$test_dir/dashboard2-rollback-$environment-unowned/trace"
    expect_failed "$environment-dashboard2-wrong-name" 'ROLLBACK_FAILED' retirement_rollback_case "$environment" wrong-name dashboard2
    ! test -e "$test_dir/dashboard2-rollback-$environment-wrong-name/trace"
    expect_failed "$environment-dashboard2-after-restart" 'DASHBOARD2_POST_RESTART_CHECK_FAILED' \
        retirement_rollback_case "$environment" after-restart dashboard2
    ! test -e "$test_dir/dashboard2-rollback-$environment-after-restart/trace"
    expect_failed "$environment-bwork-interrupt" '' retirement_rollback_case "$environment" interrupted bwork
    [ "$(cat "$test_dir/bwork-rollback-$environment-interrupted/trace")" = $'runner-stopped\nrestore' ]
    expect_failed "$environment-bwork-after-restart" 'BWORK_POST_RESTART_CHECK_FAILED' \
        retirement_rollback_case "$environment" after-restart bwork
    ! test -e "$test_dir/bwork-rollback-$environment-after-restart/trace"
done

dms_runtime_path() (
    load_guard
    policy_third_party_modules=dms
    ADDONS_PATH=$1
    verify_third_party_runtime_path
)

preview_scope() (
    load_guard
    validate_arguments "$@"
    commit=4a4f06cda34a5a6e2817e9e118f95c9945c4f2ab
    policy_modules=baseer_profit_loss_report
    QA_DATABASE=baseer_qa_20261121b
    QA_DB_CONTAINER=baseer-qa-refresh-20261121b-db-1
    QA_ODOO_VOLUME=baseer-qa-refresh-20261121b-odoo
    QA_COMPOSE_PROJECT=baseer-qa-refresh-20261121b
    QA_LOGIN_URL=http://127.0.0.1:18140/web/login
    ODOO_SERVICE=odoo
    require_safe_file() { :; }
    grep() { :; }
    systemctl() { :; }
    python3() { [ "$*" = '-I /usr/local/lib/baseer-qa-refresh/prepare-noorix-preview.py --verify-installed' ]; }
    verify_preview_scope
)
preview_scope --noorix-preview baseer-2026-11-22-noorix-net-estimate-preview 123
expect_failed preview-on-primary 'requires the isolated preview target' preview_scope baseer-2026-11-22-noorix-net-estimate-preview 123
expect_failed primary-on-preview 'only the approved standalone report' preview_scope --noorix-preview baseer-2026-11-22-noorix-net-estimate 123
preview_scope baseer-2026-11-22-noorix-net-estimate 123

route_case() (
    load_guard
    explicit_preview=0 target=primary
    local json=$1 expected=$2
    qa_serve_status() { printf '%s\n' "$json"; }
    select_active_target
    [ "$target" = "$expected" ]
)
primary_route='{"TCP":{"8443":{"HTTPS":true}},"Web":{"baseer-live-qa.tail938958.ts.net:8443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:18134"}}}}}'
preview_route='{"TCP":{"8443":{"HTTPS":true}},"Web":{"baseer-live-qa.tail938958.ts.net:8443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:18140"}}}}}'
route_case "$primary_route" primary
route_case "$preview_route" noorix-preview

addon_retirement_route_case() (
    local json=$1
    load_guard
    addon_retirement=$3 target=noorix-preview explicit_preview=$2
    qa_serve_status() { printf '%s\n' "$json"; }
    select_active_target
    verify_addon_retirement_route
)
for family in dashboard2 bwork spreadsheet_plus legacy_reports aged_receivable general_ledger; do
    addon_retirement_route_case "$preview_route" 0 "$family"
    expect_failed "$family-unrehearsed-primary" 'requires the reviewed active QA route' addon_retirement_route_case "$primary_route" 0 "$family"
    expect_failed "$family-explicit-preview" 'requires the reviewed active QA route' addon_retirement_route_case "$preview_route" 1 "$family"
done

expect_failed route-absent 'cannot safely determine active QA route' route_case '{}' primary
expect_failed route-extra 'cannot safely determine active QA route' route_case '{"TCP":{"8443":{"HTTPS":true},"443":{"HTTPS":true}},"Web":{}}' primary
expect_failed route-wrong-proxy 'cannot safely determine active QA route' route_case '{"TCP":{"8443":{"HTTPS":true}},"Web":{"baseer-live-qa.tail938958.ts.net:8443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:18141"}}}}}' primary
expect_failed route-public-proxy 'cannot safely determine active QA route' route_case '{"TCP":{"8443":{"HTTPS":true}},"Web":{"baseer-live-qa.tail938958.ts.net:8443":{"Handlers":{"/":{"Proxy":"http://0.0.0.0:18140"}}}}}' primary
expect_failed route-duplicate-key 'cannot safely determine active QA route' route_case '{"TCP":{"8443":{"HTTPS":true,"HTTPS":true}},"Web":{"baseer-live-qa.tail938958.ts.net:8443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:18140"}}}}}' primary
expect_failed route-https-integer 'cannot safely determine active QA route' route_case '{"TCP":{"8443":{"HTTPS":1}},"Web":{"baseer-live-qa.tail938958.ts.net:8443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:18140"}}}}}' primary

promoted_scope() (
    load_guard
    validate_arguments ordinary-release 123
    target=noorix-preview
    QA_DATABASE=baseer_qa_20261121b QA_DB_CONTAINER=baseer-qa-refresh-20261121b-db-1
    QA_ODOO_VOLUME=baseer-qa-refresh-20261121b-odoo QA_COMPOSE_PROJECT=baseer-qa-refresh-20261121b
    QA_LOGIN_URL=http://127.0.0.1:18140/web/login ODOO_SERVICE=odoo
    require_safe_file() { :; }; grep() { :; }; systemctl() { :; }
    python3() { [ "$*" = '-I /usr/local/lib/baseer-qa-refresh/prepare-noorix-preview.py --verify-promoted' ]; }
    verify_preview_scope
)
promoted_scope

promoted_record_case() (
    load_guard
    target=$1 explicit_preview=$2
    require_safe_file() { [ "$*" = '/usr/local/lib/baseer-qa-refresh/prepare-noorix-preview.py 750' ]; }
    python3() { printf '%s\n' "$*" >> "$test_dir/record.trace"; }
    record_promoted_release
)
promoted_record_case primary 0
promoted_record_case noorix-preview 1
! test -e "$test_dir/record.trace"
promoted_record_case noorix-preview 0
grep -Fxq -- '-I /usr/local/lib/baseer-qa-refresh/prepare-noorix-preview.py --record-promoted' "$test_dir/record.trace"

promoted_record_failure() (
    load_guard
    QA_BASE="$test_dir/record-failure" old_release="$test_dir/record-failure/old"
    CURRENT="$test_dir/record-failure/current" backup="$test_dir/record-failure/backup"
    target=noorix-preview explicit_preview=0 ODOO_SERVICE=odoo
    mkdir -p "$old_release" "$backup"
    : > "$CURRENT"
    release_switched=1 database_mutated=1 service_quiesced=1 phase_guard_active=1
    require_safe_file() { :; }; python3() { return 1; }
    restore_pair() { printf 'restore\n' >> "$QA_BASE/trace"; }
    compose_cmd() { printf 'compose %s\n' "$*" >> "$QA_BASE/trace"; }
    ln() { printf 'link %s\n' "$*" >> "$QA_BASE/trace"; }
    wait_for_login() { :; }
    verify_preview_app_source() { :; }
    record_promoted_release
)
expect_failed promoted-record-failure 'cannot seal promoted QA release' promoted_record_failure
grep -Fq 'QA_DEPLOY=ROLLED_BACK' "$test_dir/record-failure/backup/result.env"
grep -Fxq 'restore' "$test_dir/record-failure/trace"
! grep -Fq 'QA_DEPLOY=GO' "$test_dir/record-failure/backup/result.env"

preview_boot() (
    load_guard
    target=noorix-preview ODOO_SERVICE=odoo
    compose_cmd() { [ "$*" = 'up -d --no-deps --force-recreate odoo' ]; }
    start_qa_app
)
preview_boot

preview_consecutive_sources() (
    load_guard
    target=noorix-preview
    local first="$test_dir/first-release" second="$test_dir/second-release" third="$test_dir/third-release"
    mkdir "$first" "$second" "$third"
    printf 'first\n' > "$first/QA_PROMOTED_SOURCE.json"
    printf 'report\n' > "$first/fixture"
    old_release=$first stage=$second
    copy_qa_source
    test ! -e "$second/QA_PROMOTED_SOURCE.json"
    test "$(cat "$first/QA_PROMOTED_SOURCE.json")" = first
    printf 'second\n' > "$second/QA_PROMOTED_SOURCE.json"
    old_release=$second stage=$third
    copy_qa_source
    test ! -e "$third/QA_PROMOTED_SOURCE.json"
    test "$(cat "$second/QA_PROMOTED_SOURCE.json")" = second
    test "$(cat "$third/fixture")" = report
)
preview_consecutive_sources

for wrapper in baseer-qa-approve-release baseer-qa-deploy; do
    policy_case "$wrapper" dms
    policy_case "$wrapper" eh_account_dynamic_reports
    expect_failed "$wrapper-unknown" 'invalid third-party module' policy_case "$wrapper" arbitrary
    expect_failed "$wrapper-csv" 'invalid third-party module' policy_case "$wrapper" dms,eh_account_dynamic_reports
    expect_failed "$wrapper-traversal" 'invalid third-party module' policy_case "$wrapper" ../dms
    expect_failed "$wrapper-duplicate" 'duplicate THIRD_PARTY_MODULES' policy_case "$wrapper" dms duplicate
done
dms_runtime_path /usr/lib/python3/dist-packages/odoo/addons,/mnt/third-party-addons/oca_dms_19
expect_failed dms-path-missing 'QA addons path must include' dms_runtime_path /mnt/baseer-addons
expect_failed dms-path-prefix 'QA addons path must include' dms_runtime_path /mnt/third-party-addons/oca_dms_19_unreviewed

low_bytes() (
    load_guard
    stub_capacity
    qa_available_bytes() { printf '1073742423\n'; } # one byte below 2*100+200+300+1GiB
    capacity_guard prefetch
)
low_inodes() (
    load_guard
    stub_capacity
    qa_available_inodes() { printf '4145\n'; } # one below 50+4096
    capacity_guard prefetch
)
failed_estimate() (
    load_guard
    stub_capacity
    database_apparent_bytes() { return 28; }
    capacity_guard prefetch
)
backup_recheck_failure() (
    load_guard
    stub_capacity
    QA_BASE="$test_dir/backup-recheck"
    old_release="$QA_BASE/old"
    backup="$QA_BASE/backup"
    mkdir -p "$old_release" "$backup"
    release_switched=0 database_mutated=0 service_quiesced=0 phase_guard_active=1
    qa_available_bytes() { printf '1073742323\n'; } # below 200+300+1GiB
    capacity_guard backup
)
backup_capture_failure() (
    load_guard
    QA_BASE="$test_dir/backup-capture"
    old_release="$QA_BASE/old"
    backup="$QA_BASE/backup"
    QA_DB_CONTAINER=qa-db QA_ODOO_VOLUME=qa-volume QA_DATABASE=baseer_qa
    ODOO_SERVICE=odoo
    mkdir -p "$old_release" "$backup"
    release_switched=0 database_mutated=0 service_quiesced=1 phase_guard_active=1
    compose_cmd() { printf '%s\n' "$*" >> "$QA_BASE/compose.trace"; }
    wait_for_login() { return 0; }
    docker() { return 28; }
    trap rollback ERR
    capture_recovery_pair
)
filestore_capture_enospc() (
    load_guard
    QA_BASE="$test_dir/filestore-enospc"
    old_release="$QA_BASE/old"
    backup="$QA_BASE/backup"
    QA_DB_CONTAINER=qa-db QA_ODOO_VOLUME=qa-volume QA_DATABASE=baseer_qa
    ODOO_SERVICE=odoo
    mkdir -p "$old_release" "$backup"
    release_switched=0 database_mutated=0 service_quiesced=1 phase_guard_active=1
    compose_cmd() { printf '%s\n' "$*" >> "$QA_BASE/compose.trace"; }
    wait_for_login() { return 0; }
    docker() {
        printf '%s\n' "$*" >> "$QA_BASE/docker.trace"
        if [ "$1" = exec ]; then printf 'valid database dump'; return 0; fi
        [ "$1" = run ] && return 28
        return 1
    }
    trap rollback ERR
    capture_recovery_pair
)

# Invoke restore_pair as rollback does: the OR-list intentionally disables
# errexit in Bash. Every failing step must therefore have an explicit guard.
restore_step_failure() (
    load_guard
    local mode=$1
    QA_BASE="$test_dir/restore-$mode"
    old_release="$QA_BASE/old"
    backup="$QA_BASE/backup"
    QA_DB_CONTAINER=qa-db QA_ODOO_VOLUME=qa-volume QA_DATABASE=baseer_qa
    QA_ENV_FILE="$QA_BASE/runtime.env"
    ODOO_SERVICE=odoo
    mkdir -p "$old_release" "$backup"
    printf 'USER=qa_runner\n' > "$QA_ENV_FILE"
    : > "$backup/database.dump"
    sha256sum() {
        printf 'checksum\n' >> "$QA_BASE/restore.trace"
        [ "$mode" != checksum ]
    }
    compose_cmd() {
        printf 'compose %s\n' "$*" >> "$QA_BASE/restore.trace"
        [ "$mode" != stop ] || [ "$1" != stop ]
    }
    docker() {
        printf 'docker %s\n' "$*" >> "$QA_BASE/restore.trace"
        case "$mode:$*" in
            dropdb:*dropdb*|createdb:*createdb*|pg_restore:*pg_restore*|filestore_restore:run*) return 28 ;;
        esac
        return 0
    }
    if restore_pair; then
        printf 'restore unexpectedly succeeded after %s failure\n' "$mode" >&2
        return 1
    fi
    case "$mode" in
        checksum) ! grep -Fq 'compose ' "$QA_BASE/restore.trace" && ! grep -Fq 'docker ' "$QA_BASE/restore.trace" ;;
        stop) ! grep -Fq 'docker ' "$QA_BASE/restore.trace" ;;
        dropdb) ! grep -Fq 'createdb ' "$QA_BASE/restore.trace" ;;
        createdb) ! grep -Fq 'pg_restore ' "$QA_BASE/restore.trace" ;;
        pg_restore) ! grep -Fq 'docker run ' "$QA_BASE/restore.trace" ;;
    esac
)

rollback_restore_failure() (
    load_guard
    local mode=$1
    QA_BASE="$test_dir/rollback-$mode"
    CURRENT="$QA_BASE/current"
    old_release="$QA_BASE/old"
    backup="$QA_BASE/backup"
    QA_DB_CONTAINER=qa-db QA_ODOO_VOLUME=qa-volume QA_DATABASE=baseer_qa
    QA_ENV_FILE="$QA_BASE/runtime.env"
    ODOO_SERVICE=odoo
    mkdir -p "$old_release" "$backup"
    printf 'USER=qa_runner\n' > "$QA_ENV_FILE"
    : > "$backup/database.dump"
    release_switched=1 database_mutated=1 service_quiesced=1
    sha256sum() { [ "$mode" != checksum ]; }
    compose_cmd() {
        printf '%s\n' "$*" >> "$QA_BASE/compose.trace"
        [ "$mode" != stop ] || [ "$1" != stop ]
    }
    docker() {
        printf '%s\n' "$*" >> "$QA_BASE/docker.trace"
        case "$mode:$*" in
            dropdb:*dropdb*|pg_restore:*pg_restore*) return 28 ;;
        esac
        return 0
    }
    ln() { printf '%s\n' "$*" >> "$QA_BASE/link.trace"; }
    wait_for_login() { printf 'login\n' >> "$QA_BASE/compose.trace"; }
    rollback 1
)
smoke_failure() (
    load_guard
    local mode=${1:-fatal}
    QA_BASE="$test_dir/smoke-$mode"
    CURRENT="$QA_BASE/current"
    old_release="$QA_BASE/old"
    backup="$QA_BASE/backup"
    ODOO_SERVICE=odoo
    mkdir -p "$old_release" "$backup"
    : > "$CURRENT"
    if [ "$mode" = fatal ]; then
        printf 'FATAL: boot failed\n' > "$backup/odoo-smoke.log"
    elif [ "$mode" = websocket ]; then
        cat > "$backup/odoo-smoke.log" <<'EOF'
ERROR odoo.http: Exception during request handling.
Traceback (most recent call last):
KeyError: 'socket'
The above exception was the direct cause of the following exception:
Traceback (most recent call last):
RuntimeError: Couldn't bind the websocket. Is the connection opened on the evented port (8072)?
INFO werkzeug: GET /websocket?version=19.0-2 HTTP/1.1" 500 - 9 0.026 0.169
EOF
    elif [ "$mode" = traceback ]; then
        printf 'Traceback (most recent call last):\nValueError: unexpected failure\n' > "$backup/odoo-smoke.log"
    fi
    release_switched=1 database_mutated=0 service_quiesced=1 phase_guard_active=1
    compose_cmd() { printf '%s\n' "$*" >> "$QA_BASE/compose.trace"; }
    ln() { printf '%s\n' "$*" >> "$QA_BASE/link.trace"; }
    wait_for_login() { return 0; }
    verify_smoke_log
)

restore_ownership_failure() (
    load_guard
    QA_BASE="$test_dir/restore-ownership"
    QA_DATABASE=baseer_qa QA_DB_CONTAINER=qa-db QA_ENV_FILE="$QA_BASE/runtime.env"
    mkdir -p "$QA_BASE"
    printf 'USER=qa_runner\n' > "$QA_ENV_FILE"
    docker() { return 28; }
    normalize_restored_database_ownership
)

expect_failed low-bytes 'insufficient QA free bytes before prefetch' low_bytes
expect_failed low-inodes 'insufficient QA free inodes before prefetch' low_inodes
expect_failed estimate 'cannot estimate QA database size' failed_estimate
expect_failed backup-recheck 'insufficient QA free bytes before backup' backup_recheck_failure
expect_failed backup-capture '' backup_capture_failure
expect_failed filestore-enospc 'QA filestore backup failed' filestore_capture_enospc
expect_failed smoke 'fatal QA smoke log entry' smoke_failure
expect_failed smoke-read 'cannot scan QA smoke log' smoke_failure unreadable
expect_failed smoke-traceback 'fatal QA smoke log entry' smoke_failure traceback
smoke_failure websocket
expect_failed restore-ownership 'QA database ownership normalization failed' restore_ownership_failure
for step in checksum stop dropdb createdb pg_restore filestore_restore; do
    restore_step_failure "$step"
done
for mode in checksum stop dropdb pg_restore; do
    expect_failed "rollback-$mode" 'QA_DEPLOY=ROLLBACK_FAILED' rollback_restore_failure "$mode"
done

grep -Fq 'QA_DEPLOY=ROLLED_BACK' "$test_dir/backup-recheck/backup/result.env"
grep -Fq 'QA_DEPLOY=ROLLED_BACK' "$test_dir/backup-capture/backup/result.env"
grep -Fq 'up -d odoo' "$test_dir/backup-capture/compose.trace"
! grep -Fq 'QA_DEPLOY=GO' "$test_dir/backup-capture/backup/result.env"
grep -Fq 'exec qa-db' "$test_dir/filestore-enospc/docker.trace"
grep -Fq 'run --rm' "$test_dir/filestore-enospc/docker.trace"
grep -Fq 'QA_DEPLOY=ROLLED_BACK' "$test_dir/filestore-enospc/backup/result.env"
grep -Fq 'up -d odoo' "$test_dir/filestore-enospc/compose.trace"
! grep -Fq 'QA_DEPLOY=GO' "$test_dir/filestore-enospc/backup/result.env"
for mode in checksum stop dropdb pg_restore; do
    grep -Fq 'QA_DEPLOY=ROLLBACK_FAILED' "$test_dir/rollback-$mode/backup/result.env"
    ! grep -Fq 'up -d odoo' "$test_dir/rollback-$mode/compose.trace"
    ! grep -Fq 'login' "$test_dir/rollback-$mode/compose.trace"
done
! test -e "$test_dir/rollback-checksum/docker.trace"
! test -e "$test_dir/rollback-stop/docker.trace"
! test -e "$test_dir/rollback-stop/link.trace"
for mode in fatal unreadable; do
    grep -Fq 'QA_DEPLOY=ROLLED_BACK' "$test_dir/smoke-$mode/backup/result.env"
    grep -Fq 'up -d odoo' "$test_dir/smoke-$mode/compose.trace"
    grep -Fq -- "-sfn $test_dir/smoke-$mode/old $test_dir/smoke-$mode/current" "$test_dir/smoke-$mode/link.trace"
    ! grep -Fq 'QA_DEPLOY=GO' "$test_dir/smoke-$mode/backup/result.env"
done

# Guard ordering is part of the contract, not just a helper's behavior.
prefetch_line="$(grep -n '^capacity_guard prefetch$' "$deploy" | cut -d: -f1)"
fetch_line="$(grep -n '^git init --bare' "$deploy" | cut -d: -f1)"
backup_line="$(grep -n '^capacity_guard backup$' "$deploy" | cut -d: -f1)"
stop_line="$(grep -n '^compose_cmd stop "\$ODOO_SERVICE"$' "$deploy" | cut -d: -f1)"
(( prefetch_line < fetch_line && backup_line < stop_line ))
smoke_line="$(grep -n '^verify_smoke_log$' "$deploy" | cut -d: -f1)"
record_line="$(grep -n '^record_promoted_release$' "$deploy" | cut -d: -f1)"
go_line="$(grep -n "^printf 'QA_DEPLOY=GO" "$deploy" | head -n1 | cut -d: -f1)"
(( smoke_line < record_line && record_line < go_line ))
grep -Fq 'compose_cmd logs --since "$smoke_since" --no-color --tail=300' "$deploy"

for environment in qa production; do
    wrapper="$script_dir/../$environment/baseer-$environment-deploy"
    checksum_line="$(grep -Fn '$addon_retirement-recovery-check.log' "$wrapper" | cut -d: -f1)"
    runner_line="$(grep -Fn 'run --rm --no-deps -T --name "$addon_retirement_container"' "$wrapper" | cut -d: -f1)"
    receipt_line="$(grep -Fn 'grep -Fxq "${addon_retirement^^}_RETIREMENT=GO"' "$wrapper" | cut -d: -f1)"
    traffic_line="$(grep -Fn 'then addon_retirement_admitted_traffic=1; fi' "$wrapper" | cut -d: -f1)"
    (( checksum_line < runner_line && runner_line < receipt_line && receipt_line < traffic_line ))
    grep -Fq 'require_addon_retirement_helper ' "$wrapper"
done

printf 'QA_DEPLOY_GUARD_TESTS=PASS\n'
