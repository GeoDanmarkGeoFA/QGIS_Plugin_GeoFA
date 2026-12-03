# -*- coding: utf-8 -*-
"""The GeoFA plugin: the GeoFA menu and panel, and keeping the project's GeoFA layers in step with
the settings and the stored login.

This program is free software; you can redistribute it and/or modify it under the terms of the GNU
General Public License as published by the Free Software Foundation; either version 2 of the
License, or (at your option) any later version.
"""
from qgis.core import Qgis, QgsApplication, QgsProject, QgsSettings
from qgis.PyQt.QtCore import QCoreApplication, Qt, QTimer, QUrl
from qgis.PyQt.QtGui import QDesktopServices, QGuiApplication, QIcon
from qgis.PyQt.QtWidgets import QMenu, QMessageBox, QProgressDialog, QPushButton

try:
    from qgis.PyQt.QtGui import QAction  # Qt 6
except ImportError:
    from qgis.PyQt.QtWidgets import QAction  # Qt 5

from . import about, codelists, credentials, htmlfields, loader, municipalities
from .catalogue import catalogue
from .config import Settings
from .layerlocatorfilter import LayerLocatorFilter
from .loader import Mode
from .panel import LOGIN_ICON, GeoFAPanel, login_tooltip
from .settings_window import ICON as GEOFA_ICON
from .settings_window import OptionsFactory, SettingsDialog

PANEL_VISIBLE_KEY = "GeoFA/panel_visible"


def _quoted(names):
    """»A«, »B« for a message listing layer names."""
    return ", ".join(f"»{name}«" for name in names)


class GeoFA:
    """The plugin QGIS loads (see classFactory in __init__.py)."""

    def __init__(self, iface):
        self.iface = iface
        # The settings: a small window (GeoFA › Indstillinger …) and a page in QGIS's Options
        self.settings = Settings()
        self.options_factory = OptionsFactory(self.settings)
        iface.registerOptionsWidgetFactory(self.options_factory)

        self.catalogue = catalogue()
        self.mode = Mode.from_settings(self.settings)
        # Whether a GeoFA login is stored; login_changed() acts only when this changes
        self.had_login = credentials.has_login()
        self.applying = self.apply_again = False  # apply_settings() runs one at a time
        self.login_sources = {}  # GeoFA layers in the open project that need the stored login
        self.panel = None
        self.code_lists = codelists.CodeLists()
        self.code_lists.problems.connect(self.show_code_list_problems)
        self.update_offer = None  # the message bar item offering to update older forms

        self.layer_locator_filter = LayerLocatorFilter()
        self.iface.registerLocatorFilter(self.layer_locator_filter)

    def initGui(self):
        """The GeoFA menu (one submenu per spec group) and the GeoFA panel. No toolbar icon."""
        loader.ensure_symbol_path()
        loader.set_user_variable(self.mode.username)

        self.menu = QMenu("&GeoFA", self.iface.mainWindow().menuBar())
        self.menu.setToolTipsVisible(True)
        self.iface.mainWindow().menuBar().insertMenu(self.iface.firstRightStandardMenu().menuAction(), self.menu)

        searchable_layers = []
        for group, datasets in self.catalogue.groups:
            submenu = self.menu.addMenu(group)
            submenu.setToolTipsVisible(True)
            for dataset in datasets:
                action = submenu.addAction(dataset.icon(), dataset.title)
                if dataset.pending:
                    action.setToolTip("Specifikationen for dette lag kommer snart.")
                action.triggered.connect(lambda checked=False, table=dataset.table: self.add_tables([table]))
                searchable_layers.append({"title": dataset.title, "category": group, "code": dataset.code,
                                          "action": action})
        self.layer_locator_filter.set_searchable_layers(searchable_layers)
        self.menu.addSeparator()

        self.panel = GeoFAPanel(self.catalogue, self.iface.mainWindow())
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.panel)
        self.panel.setVisible(QgsSettings().value(PANEL_VISIBLE_KEY, False, type=bool))
        self.panel.visibilityChanged.connect(self.remember_panel)
        self.panel.add_requested.connect(self.add_tables)
        self.panel.remove_requested.connect(self.remove_tables)
        self.panel.login_toggled.connect(self.set_use_login)
        self.panel.settings_requested.connect(self.open_settings)
        self.panel_action = self.panel.toggleViewAction()
        self.panel_action.setText("GeoFA-panel")
        self.panel_action.setIcon(QIcon(GEOFA_ICON))
        self.menu.addAction(self.panel_action)

        # The menu owns its actions, so they go with it when the plugin is unloaded
        def action(icon, text, slot):
            item = QAction(QgsApplication.getThemeIcon(icon), text, self.menu)
            item.triggered.connect(slot)
            self.menu.addAction(item)
            return item

        # Use of the stored login (setting "wfst"): the layers then also show non-public
        # objects and can be edited
        self.login_action = QAction(QgsApplication.getThemeIcon(LOGIN_ICON), "Brug mit GeoFA-login", self.menu)
        self.login_action.setCheckable(True)
        self.login_action.toggled.connect(self.set_use_login)
        self.menu.addAction(self.login_action)
        self.settings_action = action("/mActionOptions.svg", "Indstillinger …", self.open_settings)
        self.update_forms_action = action("/mActionRefresh.svg", "Opdater formularer og kodelister", self.update_forms)
        self.update_forms_action.setToolTip("Giv projektets GeoFA-lag pluginets formularer, og hent kodelisterne "
                                            "fra GeoFA igen. Lagenes symboler og etiketter bliver, som de er.")
        self.menu.addSeparator()
        self.guide_action = action("/mActionHelpContents.svg", "Vejledning", self.open_guide)
        self.about_action = action("/mActionHelpAbout.svg", "Om pluginet …", self.about_dialog)

        for signal, slot in self.signal_connections():
            signal.connect(slot)
        self.follow_html_fields(list(QgsProject.instance().mapLayers().values()))
        self.show_mode()

    def show_mode(self):
        """Show the mode in the menu and the panel: »TESTMILJØ« in the menu title in the test
        environment, and the login action and button checked while the login is in use. Without a
        stored login the plugin is a viewer, and they are hidden."""
        self.menu.setTitle("&GeoFA" + (" — TESTMILJØ" if self.mode.test else ""))
        has_login = credentials.has_login()
        self.login_action.blockSignals(True)
        self.login_action.setChecked(self.mode.edit)
        self.login_action.blockSignals(False)
        self.login_action.setToolTip(login_tooltip(self.mode))
        self.login_action.setVisible(has_login)
        if self.panel:
            self.panel.set_mode(self.mode, has_login)

    def remember_panel(self, visible):
        QgsSettings().setValue(PANEL_VISIBLE_KEY, visible)

    def add_tables(self, tables):
        """Add GeoFA datasets (by table) to the project in the current mode."""
        datasets = [d for d in (self.catalogue.get(t) for t in tables) if d]
        progress = None
        if len(datasets) > 1:
            progress = QProgressDialog("Henter GeoFA-lag …", "Stop", 0, len(datasets), self.iface.mainWindow())
            progress.setWindowTitle("GeoFA")
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setMinimumDuration(0)
        added = []
        for i, dataset in enumerate(datasets):
            if progress:
                if progress.wasCanceled():
                    break
                progress.setLabelText(f"Henter {dataset.title} …")
                progress.setValue(i)
                QCoreApplication.processEvents()
            layer = loader.add_dataset(dataset, self.mode, self.iface.messageBar())
            if layer is not None:
                added.append((layer, dataset, loader.host_of(layer)))
        if progress:
            progress.close()
        # The dropdowns are filled from GeoFA's code lists when GeoFA answers
        self.code_lists.fill(added)
        self.iface.mapCanvas().refresh()

    def remove_tables(self, tables):
        """Remove GeoFA datasets (by table) of the chosen environment from the project (unticked in the panel).

        Layers being edited stay: their changes would be lost."""
        layers = [layer for layer, table in loader.geofa_layers()
                  if table in tables and loader.in_test(layer) == self.mode.test]
        editing = [layer for layer in layers if layer.isEditable()]
        if editing:
            self.iface.messageBar().pushMessage(
                "GeoFA", f"{_quoted(layer.name() for layer in editing)} er i redigering og blev ikke fjernet. "
                         "Gem eller fortryd først.", level=Qgis.MessageLevel.Warning, duration=10)
        remove = [layer.id() for layer in layers if not layer.isEditable()]
        if remove:
            QgsProject.instance().removeMapLayers(remove)

    def set_use_login(self, use):
        """Turn use of the stored login on or off (the menu action and the panel's button).
        Refused while a GeoFA layer is being edited: its source would change under the edits."""
        if use == self.mode.edit:
            return
        if use and not credentials.ensure_login(self.mode.username):
            self.show_mode()
            self.iface.messageBar().pushMessage(
                "GeoFA", "Der er ikke gemt et GeoFA-login. Indtast dit brugernavn og din adgangskode, og sæt hak i "
                         "»Brug mit login«.", level=Qgis.MessageLevel.Warning, duration=15)
            self.open_settings()
            return
        editing = loader.editing_layers()
        if editing:
            self.show_mode()
            self.iface.messageBar().pushMessage(
                "GeoFA", f"Gem eller fortryd redigeringen i {_quoted(layer.name() for layer in editing)}, før du skifter.",
                level=Qgis.MessageLevel.Warning, duration=15)
            return
        self.settings.set_value("wfst", use)
        self.settings.emit_updated()

    def apply_settings(self):
        """After the settings change: give the project's GeoFA layers the sources the new mode asks
        for (read-only or editable, the username, the municipality filter).

        Switching between production and test doesn't move the layers already in the
        project; it decides where new layers come from, and which layers can be edited.

        One at a time: loading a WFS layer runs Qt's event loop, where the plugin can be asked
        again (e.g. the Options dialog applies the settings as it closes, and the login check
        follows when the main window gets focus back). That request waits until the layers in
        hand are swapped, and then sees the settings as they are by then.
        """
        if self.applying:
            self.apply_again = True
            return
        self.applying = True
        try:
            self.apply_again = True
            while self.apply_again:
                self.apply_again = False
                self._apply_settings()
        finally:
            self.applying = False

    def _apply_settings(self):
        mode = Mode.from_settings(self.settings)
        loader.set_user_variable(mode.username)
        if mode != self.mode:
            changed = self.repoint_layers(mode)
            self.environment_message(mode, environment_changed=mode.test != self.mode.test,
                                     edit_turned_on=mode.edit and not self.mode.edit)
            if mode.kommune != self.mode.kommune:
                area = (f"kun objekter i {municipalities.display_name(mode.kommune)}" if mode.kommune
                        else "objekter i hele landet")
                self.iface.messageBar().pushMessage("GeoFA", f"GeoFA-lagene viser nu {area}.",
                                                    level=Qgis.MessageLevel.Info, duration=8)
            if changed:
                self.iface.mapCanvas().refresh()
        self.mode = mode
        self.show_mode()

    def repoint_layers(self, mode):
        """loader.repoint, telling the user about layers it had to leave as they were.
        Returns the number of layers given a new source."""
        # Don't swap layers while the map is still drawing them
        self.iface.mapCanvas().stopRendering()
        changed, editing, failed, public_only = loader.repoint(mode)
        bar = self.iface.messageBar()
        if public_only:
            bar.pushMessage("GeoFA", loader.NO_ACCESS_MESSAGE.format(names=_quoted(public_only)),
                            level=Qgis.MessageLevel.Warning, duration=15)
        if editing:
            bar.pushMessage("GeoFA", f"{_quoted(editing)} er i redigering og blev ikke skiftet. Gem eller fortryd, "
                                     "og skift igen.", level=Qgis.MessageLevel.Warning, duration=15)
        if failed:
            bar.pushMessage("GeoFA", f"{_quoted(failed)} kunne ikke hentes og blev ikke skiftet.",
                            level=Qgis.MessageLevel.Warning, duration=15)
        return changed

    def login_changed(self, *args):
        """Called when QGIS's password store may have changed: on authDatabaseChanged, and when
        focus returns from another window, such as Indstillinger › Godkendelse (QGIS has no signal
        for a single login being removed). If the GeoFA login appeared or disappeared, the mode is
        applied again; without a login the layers are read-only."""
        had_login, self.had_login = self.had_login, credentials.has_login()
        if had_login == self.had_login:
            return
        if not self.had_login:
            self.iface.messageBar().pushMessage(
                "GeoFA", "GeoFA-loginet er fjernet fra QGIS. Lagene viser nu kun offentlige objekter og kan "
                         "ikke redigeres.",
                level=Qgis.MessageLevel.Info, duration=10)
        self.apply_settings()

    def environment_message(self, mode, environment_changed, edit_turned_on):
        """Say what happens to layers from the other environment, when there are any."""
        others = loader.layers_outside(mode)
        if not others or not (environment_changed or edit_turned_on):
            return
        if mode.test:
            which, chosen = f"{len(others)} lag fra produktion", "testmiljøet"
        else:
            which, chosen = f"{len(others)} lag fra testmiljøet", "produktion"
        if environment_changed:
            text = ("Nye GeoFA-lag hentes nu fra testmiljøet og får »[TEST]« i navnet. " if mode.test
                    else "Nye GeoFA-lag hentes nu fra produktion. ")
            text += f"{which} bliver i projektet" + (" og kan kun vises." if mode.edit else ".")
        else:
            text = f"{which} kan kun vises, mens {chosen} er valgt."
        self.iface.messageBar().pushMessage("GeoFA", text, level=Qgis.MessageLevel.Info, duration=10)

    def project_opened(self, *args):
        loader.ensure_symbol_path()
        loader.set_user_variable(self.mode.username)
        # Projects from older versions: renamed tables, and test layers without " [TEST]".
        # Both fixes run (+, not or), and the project is marked as changed if either did anything
        if loader.fix_renamed_tables() + loader.mark_test_layers():
            QgsProject.instance().setDirty(True)
        # Current code lists from GeoFA, rather than the ones saved with the project
        self.code_lists.fill(loader.code_list_layers())
        outdated = loader.outdated_layers()
        if outdated:
            self.offer_form_update(len(outdated))

    def offer_form_update(self, count):
        """A message with an Opdater button, for layers whose form differs from the plugin's."""
        self.dismiss_update_offer()
        text = (f"{count} GeoFA-lag har ældre formularer og kodelister end pluginet." if count > 1
                else "1 GeoFA-lag har en ældre formular og kodelister end pluginet.")
        self.update_offer = self.iface.messageBar().createMessage("GeoFA", text)
        button = QPushButton("Opdater")
        button.clicked.connect(self.update_forms)
        self.update_offer.layout().addWidget(button)
        self.iface.messageBar().pushWidget(self.update_offer, Qgis.MessageLevel.Info, 0)

    def dismiss_update_offer(self):
        if self.update_offer is not None:
            try:
                self.iface.messageBar().popWidget(self.update_offer)
            except RuntimeError:  # already closed by the user
                pass
            self.update_offer = None

    def update_forms(self):
        """Give the project's GeoFA layers the plugin's forms and GeoFA's current code lists."""
        self.dismiss_update_offer()
        bar = self.iface.messageBar()
        if not loader.geofa_layers():
            bar.pushMessage("GeoFA", "Der er ingen GeoFA-lag i projektet.", level=Qgis.MessageLevel.Info, duration=5)
            return
        # Also move the layers to the plugin's current sources, e.g. the photo-link versions
        # for read-only layers
        self.repoint_layers(self.mode)
        layers = [(layer, self.catalogue.get(table)) for layer, table in loader.geofa_layers()]
        updated = [(layer, dataset, loader.host_of(layer)) for layer, dataset in layers
                   if loader.update_form(layer, dataset)]
        old_tables = loader.old_domain_layers()
        if old_tables:
            QgsProject.instance().removeMapLayers([layer.id() for layer in old_tables])
        self.code_lists.forget()
        self.code_lists.fill(updated)
        QgsProject.instance().setDirty(True)
        text = f"{len(updated)} GeoFA-lag har fået pluginets formularer; kodelisterne hentes fra GeoFA."
        if old_tables:
            text += f" {len(old_tables)} gamle domænetabeller fra den tidligere version er fjernet fra projektet."
        bar.pushMessage("GeoFA", text, level=Qgis.MessageLevel.Success, duration=10)

    def show_code_list_problems(self, problems):
        """Tell the user which of GeoFA's code lists couldn't be read; those fields show the codes."""
        def where(problem):
            return "testmiljøet" if problem["host"] == loader.TEST_HOST else "produktion"

        box = QMessageBox(self.iface.mainWindow())
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("GeoFA – kodelister")
        box.setText("Nogle af GeoFA's kodelister kunne ikke hentes, så felterne viser koderne i stedet "
                    "for teksterne:\n\n" + "\n".join(f"• {p['table']} ({where(p)})" for p in problems))
        editing = ("Du kan stadig redigere felterne ved at skrive koden. GeoFA afviser en kode, der ikke findes "
                   "i kodelisten, når du gemmer.\n\n") if credentials.has_login() else ""
        box.setInformativeText(editing + "Det er et problem med kilden hos GeoFA. Når den virker igen, henter "
                               "pluginet listerne næste gang du åbner projektet eller tilføjer laget, eller med "
                               "GeoFA › Opdater formularer og kodelister.")
        box.setDetailedText("\n\n".join(
            f"{p['table']} ({where(p)}): {p['reason']}\n" + "\n".join(f"  {field}" for field in p["fields"])
            for p in problems))
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.show()

    def about_dialog(self):
        about.show_about(self.iface.mainWindow(), len(self.catalogue.datasets()))

    def open_guide(self):
        QDesktopServices.openUrl(QUrl(about.GUIDE_URL))

    def secure_project_layers(self, *args):
        """Replace plain-text passwords in GeoFA layers (saved by older versions) with the stored login."""
        project = QgsProject.instance()
        updates = []
        for layer in project.mapLayers().values():
            if layer.providerType() == "WFS" and loader.GEOFA_DOMAIN in layer.source():
                source = credentials.secure_layer_source(layer.source())
                if source:
                    updates.append((layer, source))
        if not updates:
            return
        if not credentials.ensure_login(self.mode.username):
            # No stored login to point them at: leave the plain-text sources so the layers still load
            return
        # setDataSource is safe here (see loader.replace_layer): the project has just been read,
        # and no layer has started downloading yet
        for layer, source in updates:
            layer.setDataSource(source, layer.name(), "WFS")
        project.setDirty(True)
        self.iface.messageBar().pushMessage(
            "GeoFA",
            "Koden er fjernet fra projektets GeoFA-lag. Gem projektet for at fjerne den fra filen.",
            level=Qgis.MessageLevel.Info, duration=15)

    @staticmethod
    def project_login_sources(document=None):
        """{layer id: source} for the project's GeoFA layers that use the stored login.

        Read from the project file when QGIS passes it: if QGIS's master password prompt is
        cancelled, QGIS replaces such layers with empty placeholders under new ids, so their
        sources are only in the file.
        """
        sources = {}
        if hasattr(document, "elementsByTagName"):
            nodes = document.elementsByTagName("maplayer")
            for i in range(nodes.count()):
                element = nodes.at(i).toElement()
                source = element.firstChildElement("datasource").text()
                if credentials.uses_login(source):
                    sources[element.firstChildElement("id").text()] = source
        else:
            for layer_id, layer in QgsProject.instance().mapLayers().items():
                if credentials.uses_login(layer.source()):
                    sources[layer_id] = layer.source()
        return sources

    def check_project_login(self, document=None, *args):
        """A project with GeoFA layers that use the stored login (e.g. shared by a colleague)
        needs a GeoFA login stored in this QGIS. Without one the layers cannot load, so explain
        why and offer to enter it."""
        self.login_sources = self.project_login_sources(document)
        count = len(self.login_sources)
        if not count or credentials.ensure_login(self.mode.username):
            return
        # Let QGIS finish opening the project before showing a dialog
        QTimer.singleShot(0, lambda: self.ask_for_login(count))

    def ask_for_login(self, count):
        if self.confirm_enter_login(count):
            self.open_settings()
        if not credentials.has_login():
            self.iface.messageBar().pushMessage(
                "GeoFA",
                f"{count} GeoFA-lag kan ikke vises uden et GeoFA-login. "
                "Indtast dit login under GeoFA › Indstillinger ….",
                level=Qgis.MessageLevel.Warning, duration=15)

    def confirm_enter_login(self, count):
        box = QMessageBox(self.iface.mainWindow())
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("GeoFA")
        box.setText(f"Projektet har {count} GeoFA-lag, der kræver et GeoFA-login, "
                    "men der er ikke gemt et login i QGIS.")
        box.setInformativeText("Indtast dit eget brugernavn og din adgangskode, og sæt hak i "
                               "»Brug mit login«. Så indlæses lagene.")
        enter = box.addButton("Indtast login", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Ikke nu", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() == enter

    def open_settings(self):
        """The small settings window; OK stores the login and applies the new mode."""
        SettingsDialog(self.settings, self.iface.mainWindow()).exec()

    def reload_login_layers(self):
        """Once a login is stored, load the GeoFA layers that were waiting for it."""
        if not credentials.has_login():
            return
        project = QgsProject.instance()
        found = {layer_id: project.mapLayer(layer_id) for layer_id in self.login_sources}
        # If QGIS's master password prompt was cancelled while the project opened, QGIS
        # replaced these layers with empty placeholders; only reopening the project helps
        missing = [layer_id for layer_id, layer in found.items() if layer is None]
        waiting = [(found[layer_id], source) for layer_id, source in self.login_sources.items()
                   if found[layer_id] is not None and not found[layer_id].isValid()]
        # setDataSource is safe here (see loader.replace_layer): these layers never loaded
        for layer, source in waiting:
            layer.setDataSource(source, layer.name(), layer.providerType() or "WFS")
        # Keep only what may still load on a later try (e.g. after a corrected login)
        self.login_sources = {layer_id: source for layer_id, source in self.login_sources.items()
                              if found[layer_id] is not None and not found[layer_id].isValid()}
        if waiting:
            self.iface.mapCanvas().refresh()
            if self.login_sources:
                self.iface.messageBar().pushMessage(
                    "GeoFA",
                    f"{len(self.login_sources)} af {len(waiting)} GeoFA-lag kunne stadig ikke "
                    "indlæses med dit login.",
                    level=Qgis.MessageLevel.Warning, duration=15)
            else:
                self.iface.messageBar().pushMessage(
                    "GeoFA", "GeoFA-lagene er indlæst med dit login.",
                    level=Qgis.MessageLevel.Success, duration=10)
        if missing:
            self.iface.messageBar().pushMessage(
                "GeoFA",
                f"Dit login er gemt. Åbn projektet igen for at indlæse {len(missing)} GeoFA-lag.",
                level=Qgis.MessageLevel.Info, duration=0)

    def signal_connections(self):
        return [
            (self.settings.settings_updated, self.apply_settings),
            (self.settings.settings_updated, self.reload_login_layers),
            (QgsProject.instance().readProject, self.project_opened),
            (QgsProject.instance().readProject, self.secure_project_layers),
            (QgsProject.instance().readProject, self.check_project_login),
            (QgsProject.instance().layersAdded, self.follow_html_fields),
            (QgsProject.instance().layersRemoved, self.remove_empty_groups),
            # QGIS has no signal for one login being removed (e.g. under Indstillinger › Godkendelse),
            # so the plugin looks again whenever focus returns from another window, such as that dialog
            (QgsApplication.authManager().authDatabaseChanged, self.login_changed),
            (QGuiApplication.instance().focusWindowChanged, self.login_changed),
        ]

    @staticmethod
    def remove_empty_groups(layer_ids):
        """A GeoFA group goes with its last layer, whether removed from the panel or the Layers panel.
        Just after the removal rather than during it: the Layers panel removes several selected
        layers and groups in one go, and a group must not disappear from under it halfway."""
        QTimer.singleShot(0, loader.remove_empty_groups)

    @staticmethod
    def follow_html_fields(layers):
        """GeoFA's long descriptions: formatted while read-only, their HTML while being edited."""
        for layer in layers:
            if loader.table_of(layer):
                htmlfields.follow(layer)

    def unload(self):
        # Undo everything registered in __init__/initGui, so a plugin reload or update does
        # not leave a second options page, panel or locator filter, or a settings signal
        # pointing at this (deleted) menu.
        for signal, slot in self.signal_connections():
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        try:
            self.code_lists.problems.disconnect(self.show_code_list_problems)
        except (TypeError, RuntimeError):
            pass
        codelists.stop_fetching()
        self.dismiss_update_offer()  # its Opdater button would call this unloaded plugin
        self.iface.unregisterOptionsWidgetFactory(self.options_factory)
        self.iface.deregisterLocatorFilter(self.layer_locator_filter)
        if self.panel:
            # Closing QGIS hides the panel on the way out; that mustn't be remembered as "closed"
            try:
                self.panel.visibilityChanged.disconnect(self.remember_panel)
            except (TypeError, RuntimeError):
                pass
            self.panel.cleanup()
            self.iface.removeDockWidget(self.panel)
            self.panel.deleteLater()
        self.menu.deleteLater()
