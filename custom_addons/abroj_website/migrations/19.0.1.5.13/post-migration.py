"""Add login links to the default website's editor-owned homepage copy."""
from lxml import etree


CLASS = "contains(concat(' ', normalize-space(@class), ' '), ' {} ')"


def patch_home_arch(arch):
    """Insert missing links without replacing editor content; return unchanged input if complete."""
    root = etree.fromstring(arch.encode("utf-8"))
    changed = False
    locations = (
        ("//header[{}]//div[{}]".format(CLASS.format("abroj-v2__header"), CLASS.format("abroj-v2__header-actions")), "abroj-v2__header-cta"),
        ("//header[{}]//*[{}]//nav".format(CLASS.format("abroj-v2__header"), CLASS.format("abroj-v2__mobile-menu")), "abroj-v2__mobile-cta"),
    )
    for path, cta_class in locations:
        for container in root.xpath(path):
            if container.xpath(".//a[@href='/web/login']"):
                continue
            link = etree.Element("a", {"class": "abroj-v2__login", "href": "/web/login"})
            etree.SubElement(link, "t", {"t-if": "is_ar"}).text = "تسجيل الدخول"
            etree.SubElement(link, "t", {"t-else": ""}).text = "Login"
            ctas = container.xpath(".//a[{}]".format(CLASS.format(cta_class)))
            if ctas:
                ctas[0].addprevious(link)
            else:
                container.append(link)
            changed = True
    return etree.tostring(root, encoding="unicode") if changed else arch


def migrate(cr, version):
    from odoo import SUPERUSER_ID, api

    env = api.Environment(cr, SUPERUSER_ID, {})
    website = env.ref("website.default_website")
    views = env["ir.ui.view"].sudo().with_context(lang=None, no_cow=True, active_test=False).search([
        ("key", "=", "abroj_website.home"),
        ("website_id", "=", website.id),
    ])
    for view in views:
        arch = patch_home_arch(view.arch_db)
        if arch != view.arch_db:
            view.write({"arch_db": arch})
