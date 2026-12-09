import { registry } from "@web/core/registry";

registry.category("actions").add("baseer_accounting_dashboard", (env) =>
    env.services.orm.call("account.journal", "baseer_open_accounting_dashboard", [])
);
