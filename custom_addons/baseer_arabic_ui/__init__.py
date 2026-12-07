"""Arabic terminology and presentation overrides for Heritage reports."""


def pre_init_hook(env):
    xmlids = env["ir.model.data"]

    # Transfer ownership before XML loading so existing inherited views keep their IDs.
    for name in ("arabic_dynamic_pdf", "arabic_pdf_footer"):
        old = xmlids.search([("module", "=", "baseer_report_layout"), ("name", "=", name)])
        if not old:
            continue
        new = xmlids.search([("module", "=", "baseer_arabic_ui"), ("name", "=", name)])
        if old.model != "ir.ui.view" or (new and (new.model != old.model or new.res_id != old.res_id)):
            raise RuntimeError(f"Conflicting external IDs for the Heritage view {name}")
        if new:
            old.unlink()
        else:
            old.module = "baseer_arabic_ui"
