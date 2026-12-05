"""Test the COW patch without an Odoo registry."""
import importlib.util
from pathlib import Path
from unittest import TestCase

from lxml import etree


migration_path = Path(__file__).resolve().parents[1] / "migrations/19.0.1.5.13/post-migration.py"
spec = importlib.util.spec_from_file_location("homepage_login_migration", migration_path)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


class TestHomepageLoginMigration(TestCase):
    def test_preserves_editor_content_and_is_idempotent(self):
        arch = '''<data><xpath expr="//div" position="replace"><main>
          <style>.editor-project { color: red; }</style><section class="abroj-v2__hero">
            <header class="abroj-v2__header"><div class="abroj-v2__header-actions">
              <a class="abroj-v2__language" href="/language">EN</a>
              <a class="abroj-v2__header-cta" href="#contact">Quote</a>
            </div><details class="abroj-v2__mobile-menu"><nav>
              <a href="#contact">Contact</a><a class="abroj-v2__mobile-cta" href="#contact">Quote</a>
            </nav></details></header><p>Editor content</p>
          </section></main></xpath></data>'''
        patched = migration.patch_home_arch(arch)
        root = etree.fromstring(patched.encode())
        self.assertEqual(root.xpath("string(//style)"), ".editor-project { color: red; }")
        self.assertEqual(root.xpath("string(//p)"), "Editor content")
        for container in root.xpath("//div[@class='abroj-v2__header-actions'] | //details/nav"):
            links = container.xpath("./a[@href='/web/login']")
            self.assertEqual(len(links), 1)
            self.assertEqual(links[0].xpath("string(t[@t-if='is_ar'])"), "تسجيل الدخول")
            self.assertEqual(links[0].xpath("string(t[@t-else])"), "Login")
            self.assertIn("cta", links[0].getnext().get("class"))
        self.assertEqual(migration.patch_home_arch(patched), patched)

    def test_existing_relative_link_only_skips_its_own_location(self):
        arch = '''<main><header class="abroj-v2__header">
          <div class="abroj-v2__header-actions"><a href="/web/login">Existing</a></div>
          <details class="abroj-v2__mobile-menu"><nav><a href="https://baseer.abroj.sa/web/login">Old</a></nav></details>
        </header></main>'''
        root = etree.fromstring(migration.patch_home_arch(arch).encode())
        self.assertEqual(len(root.xpath("//div/a[@href='/web/login']")), 1)
        self.assertEqual(len(root.xpath("//nav/a[@href='/web/login']")), 1)
        self.assertEqual(root.xpath("string(//div/a)"), "Existing")
