from pathlib import Path
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from basket_wordpress_sync.models import PartialScore
from basket_wordpress_sync.wordpress.adapters import TextEditorWidgetAdapter
from basket_wordpress_sync.wordpress.contexts import TeamSectionAnchor, PERIOD_LABEL_RE
from basket_wordpress_sync.wordpress.service import ElementorUpdateService
from basket_wordpress_sync.wordpress.match_layout import reconcile_match_layout


def widget(id, text, x, y, type="heading"):
    return {"dataId": id, "text": text, "x": x, "y": y, "width": 100, "height": 20, "type": type}


def make_anchor(periods=(6, 6)):
    catalog = [widget("team", "Alevin Femenino Rubiocar", 0, 0), widget("comp", "LIGA", 0, 80), widget("group", "GRUPO 8", 500, 80)]
    for match, count in enumerate(periods):
        top = 200 + match * 800
        p = f"m{match}"
        catalog += [widget(p + "home", "Local", 0, top), widget(p + "score", "65 - 15", 400, top), widget(p + "away", "Visitante", 800, top)]
        for i in range(count):
            label = f"{i+1}P" if count == 6 else f"{i+1}C" if i < 4 else "TE"
            catalog.append(widget(p + f"label{i+1}", label, 200 + i * 100, top + 100))
        for side, y in (("home", top + 200), ("away", top + 300)):
            catalog.append(widget(p + side + "name", side, 0, y))
            for i in range(count):
                catalog.append(widget(p + side + str(i+1), "9", 200 + i * 100, y))
        catalog += [widget(p + "roster", "JUGADORAS: original", 0, top + 400, "text_editor"), widget(p + "body", "Cronica", 0, top + 500, "text_editor")]
    catalog.append(widget("next", "Alevin Masculino Negro", 0, 3000))
    catalog[0]["width"] = catalog[-1]["width"] = 1000
    locator = Mock()
    locator.count.return_value = 1
    locator.first = locator
    preview = SimpleNamespace(page=Mock(), locator=lambda selector: locator)
    return TeamSectionAnchor(preview, "Alevin Femenino Rubiocar", None, None, {}, widget_catalog=catalog, current_widget=catalog[0])


class MatchIsolationTests(unittest.TestCase):
    def test_two_matches_have_disjoint_fields_and_preserve_team_boundary(self):
        views = make_anchor().match_anchors()
        self.assertEqual(len(views), 2)
        for i, view in enumerate(views):
            fields = view._structured_field_widgets()
            self.assertEqual(fields["score"]["dataId"], f"m{i}score")
            self.assertEqual(fields["chronicle_text"]["dataId"], f"m{i}body")
            self.assertEqual(fields["players_text"]["dataId"], f"m{i}roster")
            self.assertEqual(fields["away_period_6"]["dataId"], f"m{i}away6")
            self.assertNotIn("next", [w["dataId"] for w in view._block_widgets()])

    def test_single_match_without_layout_change_makes_no_editor_calls(self):
        anchor = make_anchor((6,))
        self.assertEqual(len(anchor.prepare_match_layout([6])), 1)
        anchor.preview.page.evaluate.assert_not_called()

    def test_missing_body_is_rejected_before_any_mutation(self):
        anchor = make_anchor()
        anchor.widget_catalog = [w for w in anchor.widget_catalog if w["dataId"] != "m1body"]
        with self.assertRaisesRegex(LookupError, "roster y cronica"):
            anchor.prepare_match_layout([6, 6])
        anchor.preview.page.evaluate.assert_not_called()

    def test_overtime_te_is_a_real_fifth_column(self):
        view = make_anchor((5,)).match_anchors()[0]
        self.assertTrue(PERIOD_LABEL_RE.fullmatch("TE"))
        self.assertEqual(view._structured_field_widgets()["away_period_5"]["dataId"], "m0away5")

    def test_layout_payload_excludes_team_metadata_and_next_team(self):
        anchor = make_anchor()
        reconcile_match_layout(anchor, anchor.match_anchors(), [6])
        payload = anchor.preview.page.evaluate.call_args.args[1]
        self.assertIn("team", payload["protectedIds"])
        removed = payload["matches"][1]["remove"]
        self.assertIn("m1roster", removed)
        self.assertIn("m1body", removed)
        self.assertNotIn("team", removed)
        self.assertNotIn("next", removed)


class MatchUpdateTests(unittest.TestCase):
    def service(self):
        service = object.__new__(ElementorUpdateService)
        service.settings = SimpleNamespace(runtime=SimpleNamespace(
            section_period_counts={"junior": 4, "alevin": 6},
            period_label_templates={4: "{index}C", 6: "{index}P"}, overtime_label="PR",
            empty_chronicle_placeholder="-"))
        return service

    def test_overtime_does_not_get_truncated_to_four(self):
        service = self.service()
        anchor = make_anchor((5,)).match_anchors()[0]
        chronicle = SimpleNamespace(partials=[PartialScore(label=str(i), home_score=5, away_score=7) for i in range(5)])
        self.assertEqual(service._period_slot_count("junior", anchor, chronicle), 5)
        updates = service._build_period_updates(5, chronicle, regulation_count=4)
        self.assertEqual(updates[-1]["label"], "PR")
        self.assertEqual(updates[-1]["away_weight"], "bold")

    def test_six_alevin_periods_are_not_overtimes(self):
        updates = self.service()._build_period_updates(6, SimpleNamespace(partials=[]), regulation_count=6)
        self.assertEqual([u["label"] for u in updates], [f"{i}P" for i in range(1, 7)])
        self.assertTrue(all(u["home_value"] == u["away_value"] == "-" for u in updates))

    def test_each_match_updates_its_own_body_and_roster(self):
        service = self.service()
        service._safe_header_update = Mock(return_value=1)
        service._safe_text_update = Mock(return_value=1)
        service._existing_roster_text = Mock(return_value="")
        views = make_anchor().match_anchors()
        for i, view in enumerate(views):
            c = SimpleNamespace(home_team=f"Local {i}", away_team=f"Rival {i}", home_score=65+i,
                                away_score=15, partials=[], players_text=f"JUGADORAS: Jugadora {i}",
                                body_paragraphs=[f"Relato {i}"])
            service._update_match(view, None, None, "alevin", c)
        texts = service._safe_text_update.call_args_list
        self.assertEqual([c.args[2] for c in texts], ["players_text", "chronicle_text"] * 2)
        self.assertEqual([c.kwargs["players_text"] for c in texts if c.args[2] == "players_text"],
                         ["JUGADORAS: Jugadora 0", "JUGADORAS: Jugadora 1"])
        self.assertEqual([c.kwargs["paragraphs"] for c in texts if c.args[2] == "chronicle_text"],
                         [["Relato 0"], ["Relato 1"]])
        self.assertIs(texts[-1].args[0], views[1])

    def test_roster_keeps_existing_coaches_when_word_has_only_players(self):
        service = self.service()
        result = service._roster_value(
            "JUGADORAS: Lucia Pérez",
            "JUGADORAS: Nombre antiguo\n1º Entrenador: Ana García\n2º Entrenador: Berta López",
        )
        self.assertEqual(result, "JUGADORAS: Lucia Pérez\n1º Entrenador: Ana García\n2º Entrenador: Berta López")

    def test_roster_uses_word_coaches_instead_of_old_coaches(self):
        service = self.service()
        result = service._roster_value(
            "JUGADORAS: Lucia Pérez\n1º Entrenador: Nuevo técnico",
            "JUGADORAS: Nombre antiguo\n1º Entrenador: Técnico antiguo",
        )
        self.assertIn("Nuevo técnico", result)
        self.assertNotIn("Técnico antiguo", result)


class LocalBrowserLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch(headless=True)
        except Exception:
            cls.playwright.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 1200, "height": 900})
        self.page.route("**/*", lambda route: route.abort())
        self.page.set_content('<style>body{margin:0} main{width:1000px;padding-top:600px} h2,p{margin:0;font:16px sans-serif}</style><main></main>')
        self.page.add_script_tag(content=(ROOT / "tests/fixtures/elementor_editor_mock.js").read_text(encoding="utf-8"))

    def tearDown(self):
        self.page.close()

    def install(self, period_counts, *, grid=False, photos=None, shared=False, duplicate_heading=False):
        def h(id, title):
            return {"id": id, "elType": "widget", "widgetType": "heading", "settings": {"title": title}}
        def row(id, children):
            return {"id": id, "elType": "container", "settings": {"flex_direction": "row"}, "elements": children}
        models = [h("team", "Alevin Femenino Rubiocar"), row("meta", [h("comp", "LIGA"), h("group", "GRUPO 8")])]
        for i, count in enumerate(period_counts):
            p = f"m{i}"
            models.append(row(p + "scoreRow", [h(p+"home", "Local"), h(p+"score", "65 - 15"), h(p+"away", "Visitante")]))
            models.append(row(p+"labels", [h(p+f"label{j}", f"{j}P" if count == 6 else f"{j}C" if j < 5 else "TE") for j in range(1,count+1)]))
            for side in ("home", "away"):
                models.append(row(p+side+"Row", [h(p+side+"name", side)] + [h(p+side+str(j), "9") for j in range(1,count+1)]))
            models.extend({"id": p+k, "elType": "widget", "widgetType": "text-editor", "settings": {"editor": text}} for k,text in (("roster","JUGADORAS: original"),("body","Cronica original")))
        models.append(h("next", "Alevin Masculino Negro"))
        if duplicate_heading:
            models.append(h("duplicate", "Alevin Femenino Rubiocar"))
        if photos:
            for sibling, items in photos.items():
                index = next(i for i, model in enumerate(models) if model["id"] == sibling)
                models[index:index] = items
        if grid:
            for model in models:
                if model["id"].endswith(("labels", "homeRow", "awayRow")):
                    model["settings"].update(container_type="grid", grid_columns_grid={"unit": "fr", "size": len(model["elements"])})
        if shared:
            models[0]["fixtureStyle"] = models[-1]["fixtureStyle"] = "width:400px"
            models = [{"id": "shared", "elType": "container", "elements": models}]
        self.page.evaluate("models => window.installEditor(models)", models)
        preview = SimpleNamespace(root=lambda: self.page, locator=self.page.locator, page=self.page)
        anchor = TeamSectionAnchor(preview, "Alevin Femenino Rubiocar", self.page.locator('[data-id="team"]'), self.page.locator('main'), {},
                                   boundary_keys=["ALEVIN FEMENINO RUBIOCAR", "ALEVIN MASCULINO NEGRO"])
        anchor._prime_widget_catalog()
        anchor._set_current_widget_by_data_id("team")
        return anchor

    def test_second_match_is_inserted_before_next_team_in_shared_wrapper(self):
        anchor = self.install([4], shared=True)
        matches = anchor.prepare_match_layout([4, 4])
        self.assertEqual(len(matches), 2)
        for i, match in enumerate(matches):
            match.replace_text_widget("chronicle_text", f"<p>Relato {i}</p>")
            self.assertEqual(match.field_locator("chronicle_text").inner_text(), f"<p>Relato {i}</p>")
        self.assertEqual(self.page.locator('[data-id="shared"] > .basket-sync-match + [data-id="next"]').count(), 1)
        self.assertEqual(self.page.locator('[data-id="next"]').inner_text(), "Alevin Masculino Negro")

    def test_absent_team_is_removed_entirely_from_shared_wrapper(self):
        anchor = self.install([6], shared=True, photos={"m0labels": [self.image_model("team-photo")]})
        anchor = TeamSectionAnchor.locate(anchor.preview, "Alevín Femenino Rubiocar", {},
                                          boundary_texts=["Alevin Femenino Rubiocar", "Alevin Masculino Negro"],
                                          expected_order=2, exact_heading=True)
        anchor.strict_fields = True
        self.assertTrue(anchor.remove_entire_block())
        self.assertEqual(self.page.locator('[data-id="shared"] > [data-id]').evaluate_all("nodes => nodes.map(n => n.dataset.id)"), ["next"])

    def test_exact_deletion_lookup_rejects_duplicate_headings(self):
        anchor = self.install([6], duplicate_heading=True)
        with self.assertRaisesRegex(LookupError, "hay 2"):
            TeamSectionAnchor.locate(anchor.preview, "Alevin Femenino Rubiocar", {}, exact_heading=True)
        self.assertEqual(self.page.locator('[data-id="team"], [data-id="duplicate"]').count(), 2)

    @staticmethod
    def image_model(widget_id, *, marked=False):
        return {"id": widget_id, "elType": "widget", "widgetType": "image", "fixtureStyle": "width:320px;height:180px",
                "settings": {"image": {"id": 1, "url": "https://example.test/old.jpg"},
                             "_css_classes": "basket-sync-team-photo" if marked else ""}}

    def test_replaces_native_photo_and_removes_only_legacy_duplicate(self):
        original = {"id": "native-photo", "elType": "container", "fixtureStyle": "width:320px;height:180px",
                    "settings": {"background_image": {"id": 1, "url": "https://example.test/old.jpg"},
                                 "css_classes": "existing-style"}}
        other = self.image_model("unrelated")
        other["fixtureStyle"] += ";margin-left:200px"
        anchor = self.install([6], photos={
            "m0labels": [original],
            "m0body": [other, self.image_model("old-duplicate", marked=True)],
            "next": [self.image_model("sponsor", marked=True)],
        })
        crest = {"id": 99, "url": "https://example.test/crest.png"}
        self.assertEqual(anchor.set_team_photo_media(crest, fallback=True), "native-photo")
        self.assertEqual(anchor.set_team_photo_media(crest, fallback=True), "native-photo")
        settings = self.page.evaluate("elementor.documents.getCurrent().container.children.find(n => n.id === 'native-photo').raw.settings")
        self.assertEqual(settings["background_image"], crest)
        self.assertEqual(settings["background_size"], "contain")
        self.assertEqual(settings["css_classes"], "existing-style basket-sync-team-photo")
        self.assertEqual(self.page.locator('[data-id="old-duplicate"]').count(), 0)
        for widget_id in ("unrelated", "sponsor"):
            self.assertEqual(self.page.locator(f'[data-id="{widget_id}"] img').get_attribute("src"), "https://example.test/old.jpg")

    def test_without_native_photo_does_not_overwrite_or_delete_legacy_widget(self):
        anchor = self.install([6], photos={"m0body": [self.image_model("old-duplicate", marked=True)]})
        with self.assertRaisesRegex(LookupError, "0 candidatos"):
            anchor.set_team_photo_media({"id": 99, "url": "https://example.test/new.jpg"})
        self.assertEqual(self.page.locator('[data-id="old-duplicate"] img').get_attribute("src"), "https://example.test/old.jpg")

    def test_replaces_existing_image_widget_without_creating_another(self):
        anchor = self.install([6], photos={"m0labels": [self.image_model("native-photo")]})
        media = {"id": 99, "url": "https://example.test/new.jpg"}
        self.assertEqual(anchor.set_team_photo_media(media), "native-photo")
        images = self.page.locator('main img')
        self.assertEqual(images.count(), 1)
        self.assertEqual(images.first.get_attribute("src"), media["url"])

    def test_ambiguous_original_photos_are_not_modified(self):
        anchor = self.install([6], photos={"m0labels": [self.image_model("first"), self.image_model("second")]})
        with self.assertRaisesRegex(LookupError, "2 candidatos"):
            anchor.set_team_photo_media({"id": 99, "url": "https://example.test/new.jpg"})
        self.assertEqual(self.page.locator('main img[src="https://example.test/old.jpg"]').count(), 2)

    def test_create_second_match_and_repeat_is_idempotent(self):
        anchor = self.install([6])
        matches = anchor.prepare_match_layout([6, 6])
        self.assertEqual(len(matches), 2)
        first, second = [m._structured_field_widgets() for m in matches]
        self.assertNotEqual(first["chronicle_text"]["dataId"], second["chronicle_text"]["dataId"])
        self.assertEqual(second["players_text"]["text"], "JUGADORAS: original")
        self.assertEqual(len(anchor.prepare_match_layout([6, 6])), 2)
        self.assertEqual(self.page.locator('.basket-sync-match').count(), 1)
        self.assertEqual(self.page.locator('[data-id="next"]').inner_text(), "Alevin Masculino Negro")

    def test_replace_chronicle_does_not_keep_old_text_or_touch_other_widgets(self):
        first, second = self.install([6, 6]).match_anchors()
        panel = Mock()
        adapter = TextEditorWidgetAdapter(panel)
        self.assertEqual(adapter.update_field(first, "chronicle_text", paragraphs=["Nuevo <relato>", "Fin & cierre"]), "widget")
        self.assertEqual(self.page.locator('[data-id="m0body"]').inner_text(), "<p>Nuevo &lt;relato&gt;</p><p>Fin &amp; cierre</p>")
        self.assertEqual(self.page.locator('[data-id="m0roster"]').inner_text(), "JUGADORAS: original")
        self.assertEqual(second.field_locator("chronicle_text").inner_text(), "Cronica original")
        self.assertTrue(self.page.evaluate("elementor.documents.getCurrent().editor.isChanged"))
        self.assertEqual(panel.mock_calls, [])

    def test_replace_chronicle_rejects_a_partial_write(self):
        match = self.install([6]).match_anchors()[0]
        self.page.evaluate("""() => {
          const run = window.$e.run;
          window.$e.run = (command, args) => run(command, {
            ...args, settings: {editor: args.settings.editor + args.container.raw.settings.editor}
          });
        }""")
        with self.assertRaisesRegex(Exception, "no confirmo el reemplazo completo"):
            match.replace_text_widget("chronicle_text", "<p>Texto nuevo</p>")

    def test_expand_four_to_five_real_columns(self):
        anchor = self.install([4])
        fields = anchor.prepare_match_layout([5])[0]._structured_field_widgets()
        for prefix in ("period_label", "home_period", "away_period"):
            self.assertIn(prefix + "_5", fields)
        self.assertEqual(self.page.locator('[data-id="m0roster"]').inner_text(), "JUGADORAS: original")

    def test_expand_grid_table_keeps_all_cells_in_one_row(self):
        anchor = self.install([4], grid=True)
        fields = anchor.prepare_match_layout([5])[0]._structured_field_widgets()
        for prefix in ("period_label", "home_period", "away_period"):
            a, b = fields[prefix + "_1"], fields[prefix + "_5"]
            self.assertAlmostEqual(a["y"], b["y"], delta=1)
            self.assertLess(a["x"], b["x"])

    def test_catalog_excludes_footer_widgets_from_other_documents(self):
        anchor = self.install([6])
        self.page.evaluate("""() => {
          const main = document.querySelector('main');
          main.classList.add('elementor'); main.dataset.elementorId = '123';
          const footer = document.createElement('div');
          footer.innerHTML = '<div class="elementor-widget elementor-widget-text-editor" data-id="footer">Footer</div>';
          document.body.append(footer);
        }""")
        anchor.preview.page = SimpleNamespace(url="https://example.test/wp-admin/post.php?post=123&action=elementor")
        anchor.widget_catalog.clear()
        anchor._prime_widget_catalog()
        self.assertNotIn("footer", [w["dataId"] for w in anchor.widget_catalog])

    def test_remove_whole_surplus_match_without_touching_roster_of_first(self):
        anchor = self.install([6, 6])
        self.assertEqual(len(anchor.prepare_match_layout([6])), 1)
        self.assertEqual(self.page.locator('[data-id="m1body"]').count(), 0)
        self.assertEqual(self.page.locator('[data-id="m1scoreRow"]').count(), 0)
        self.assertEqual(self.page.locator('[data-id="m0roster"]').count(), 1)
        self.assertEqual(self.page.locator('[data-id="team"]').count(), 1)
        self.assertEqual(self.page.locator('[data-id="next"]').count(), 1)

    @unittest.skipUnless(os.environ.get("BASKET_SYNC_TEST_DOCX"), "Optional real DOCX simulation")
    def test_real_docx_match_values_in_local_editor(self):
        from basket_wordpress_sync.parser import ChronicleParser
        from basket_wordpress_sync.planner import DryRunPlanner
        from basket_wordpress_sync.settings import load_settings
        from basket_wordpress_sync.normalizer.text import format_team_display

        settings = load_settings(ROOT)
        chronicles = ChronicleParser().parse_docx(Path(os.environ["BASKET_SYNC_TEST_DOCX"]))
        service = object.__new__(ElementorUpdateService)
        service.settings = settings
        service._safe_team_photo_update = Mock(return_value=0)

        def write_header(anchor, adapter, field, value, **kwargs):
            if value is None:
                return 0
            target = anchor._structured_field_widgets()[field]["dataId"]
            self.page.evaluate("""async ({id, title}) => {
              const root = window.elementor.documents.getCurrent().container;
              const find = n => n.id === id ? n : n.children.map(find).find(Boolean);
              await window.$e.run('document/elements/settings', {container: find(root), settings: {title}});
            }""", {"id": target, "title": value})
            return 1

        service._safe_header_update = write_header
        teams = games = overtimes = doubles = 0
        for section in dict.fromkeys(t.section for t in settings.teams):
            plan = DryRunPlanner(settings.teams).build_plan(section, chronicles)
            self.assertFalse([e for e in plan.errors if e.level == "error"])
            for mapped in plan.updates:
                base = settings.runtime.section_period_counts.get(section, 4)
                anchor = self.install([base])
                service._update_block(anchor=anchor, side_panel=None, mapped_chronicle=mapped)
                views = anchor.match_anchors()
                self.assertEqual(len(views), len(mapped.all_chronicles))
                for view, match in zip(views, mapped.all_chronicles):
                    fields = view._structured_field_widgets()
                    def text(name):
                        return self.page.locator('[data-id="' + fields[name]["dataId"] + '"]').inner_text()
                    self.assertEqual(text("home_team"), format_team_display(match.home_team))
                    self.assertEqual(text("away_team"), format_team_display(match.away_team))
                    self.assertEqual(text("score"), f"{match.home_score} - {match.away_score}")
                    adapter = TextEditorWidgetAdapter(None)
                    wanted_players = (adapter.compose_html(paragraphs=[], players_text=match.players_text)
                                      if match.players_text else "JUGADORAS: original")
                    self.assertEqual(text("players_text"), wanted_players)
                    wanted_body = [p for p in match.body_paragraphs if p and p.strip()] or ["-"]
                    self.assertEqual(text("chronicle_text"), adapter.compose_html(paragraphs=wanted_body))
                    for i, partial in enumerate(match.partials, 1):
                        home, away, _ = service._period_display_values(partial)
                        self.assertEqual(text(f"home_period_{i}"), home)
                        self.assertEqual(text(f"away_period_{i}"), away)
                    if len(match.partials) > base:
                        self.assertEqual(text(f"period_label_{base + 1}"), settings.runtime.overtime_label)
                        overtimes += 1
                    games += 1
                teams += 1
                doubles += len(views) > 1
        print(f"\nLocal DOCX simulation: {teams} teams, {games} games, {doubles} double fixtures, {overtimes} overtimes; no network.")


if __name__ == "__main__":
    unittest.main()
