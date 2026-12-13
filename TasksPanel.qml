import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

// Tasks: your Google Tasks as a bar panel, beside Wi-Fi and Bluetooth.
//
// The bar icon shows how many tasks are open (urgent color when one is
// overdue). Click it, or press SUPER + ALT + D, and the panel grows out of
// it with the add field focused: type, Enter. Down moves into the list.
//
// tasks.py owns the data (Google, the offline queue, the cache file). This
// file only reads the cache and asks tasks.py to change things.
//
// shell.json settings: refreshMinutes (background pull, default 10, 0 = off)
// and showCount (default false).
Panel {
  id: root
  moduleName: "saksham.tasks"
  ipcTarget: "saksham.tasks"

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  readonly property int refreshMinutes: Math.max(0, Number(setting("refreshMinutes", 10)) || 0)
  readonly property bool showCount: setting("showCount", false) === true

  // ---- Data, as tasks.py last wrote it
  property var cache: null
  property var lists: []
  property string listId: ""
  property bool showCompleted: false
  property var rows: []
  property string lastSignature: ""
  property date today: new Date()

  readonly property string status: cache ? String(cache.status || "unknown") : "unknown"
  readonly property int pending: cache ? Number(cache.pending || 0) : 0
  readonly property bool needsSetup: status === "setup"
  readonly property bool needsSignIn: status === "signedout" || status === "reauth"
  readonly property bool ready: lists.length > 0
  readonly property var currentList: ready ? lists[Model.listIndex(lists, listId)] : null
  readonly property int doneCount: currentList ? Model.completedCount(currentList.tasks) : 0
  readonly property var counts: Model.counts(lists, today)

  // ---- Panel state
  property bool cursorActive: false
  property int selectedIndex: 0
  property string selectedId: ""
  property string draft: ""
  property string editingId: ""
  readonly property bool editing: editingId !== ""
  readonly property var draftParse: Model.parseDraft(draft, today)
  property var confirm: null           // { kind: "delete" | "clear", task, count }
  readonly property bool confirming: confirm !== null
  property string statusText: ""
  property string statusTone: "ok"     // ok | warn | error

  readonly property color fg: bar ? bar.foreground : Commons.Color.foreground
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family
  readonly property color dim: Qt.darker(fg, 1.4)
  readonly property color faint: Qt.darker(fg, 1.8)
  readonly property color hoverFill: Style.hoverFillFor(fg, Commons.Color.accent)
  readonly property color selectedFill: Style.selectedFillFor(fg, Commons.Color.accent)

  readonly property string helperPath: decodeURIComponent(String(Qt.resolvedUrl("tasks.py")).replace(/^file:\/\//, ""))
  readonly property string cachePath: (Quickshell.env("XDG_CACHE_HOME") || (Quickshell.env("HOME") + "/.cache")) + "/omarchy-tasks/tasks.json"

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  onOpenedChanged: {
    if (opened) {
      today = new Date()
      cursorActive = false
      confirm = null
      statusText = ""
      cancelEdit()
      cacheFile.reload()
      sync(15)
    } else {
      confirm = null
    }
  }

  onReadyChanged: if (opened && ready) Qt.callLater(focusField)

  // ---- Data
  function applyCache(text) {
    var data = null
    try { data = JSON.parse(text) } catch (e) { data = null }
    if (!data || !Array.isArray(data.lists)) return   // half-written or missing: keep what we have
    cache = data
    lists = data.lists
    today = new Date()
    if (lists.length > 0 && Model.listIndex(lists, listId) === 0) listId = lists[0].id
    rebuild(true)
  }

  function rebuild(keepSelection) {
    var id = keepSelection ? selectedId : ""
    var previous = keepSelection ? selectedIndex : 0
    var next = currentList ? Model.arrange(currentList.tasks, showCompleted) : []
    var signature = Model.signature(next)
    if (signature !== lastSignature) {
      lastSignature = signature
      rows = next
    }
    selectedIndex = Model.reselect(rows, id, previous)
    selectedId = rows.length > 0 ? rows[selectedIndex].id : ""
    if (rows.length === 0) cursorActive = false
    if (confirm && confirm.task && !rowById(confirm.task.id)) confirm = null
    Qt.callLater(revealSelected)
  }

  function rowById(id) {
    for (var i = 0; i < rows.length; i++) if (rows[i].id === id) return rows[i]
    return null
  }

  function currentRow() {
    return cursorActive && selectedIndex >= 0 && selectedIndex < rows.length ? rows[selectedIndex] : null
  }

  // ---- Focus: the add field, or the list
  function content() { return panel.loadedContent }

  function focusField() {
    var c = content()
    if (c && c.addField && c.addField.visible) c.addField.forceActiveFocus()
  }

  function focusList(index) {
    if (rows.length === 0) return
    cursorActive = true
    setSelected(index)
    var c = content()
    if (c) c.forceActiveFocus()
  }

  function setSelected(index) {
    if (index < 0 || index >= rows.length) return
    selectedIndex = index
    selectedId = rows[index].id
    revealSelected()
  }

  function revealSelected() {
    var c = content()
    if (c && c.taskList && rows.length > 0) c.taskList.positionViewAtIndex(selectedIndex, ListView.Contain)
  }

  function moveCursor(dy) {
    if (rows.length === 0) return
    if (dy < 0 && selectedIndex === 0) {
      cursorActive = false
      focusField()
      return
    }
    setSelected(Math.max(0, Math.min(rows.length - 1, selectedIndex + dy)))
  }

  function switchList(delta) {
    if (lists.length < 2) return
    var i = Model.listIndex(lists, listId)
    pickList((i + delta + lists.length) % lists.length)
  }

  function pickList(index) {
    if (index < 0 || index >= lists.length) return
    listId = lists[index].id
    cancelEdit()
    selectedIndex = 0
    selectedId = ""
    rebuild(false)
  }

  function setShowCompleted(on) {
    showCompleted = on
    rebuild(true)
  }

  // ---- Talking to tasks.py. Changes run one at a time, in order.
  property var commandQueue: []

  function run(args) {
    commandQueue = commandQueue.concat([args])
    runNext()
  }

  function runNext() {
    if (commandProcess.running || commandQueue.length === 0) return
    var next = commandQueue[0]
    commandQueue = commandQueue.slice(1)
    commandProcess.command = ["python3", helperPath].concat(next)
    commandProcess.running = true
  }

  function commandFinished(text) {
    var result = null
    try { result = JSON.parse(text) } catch (e) { result = null }
    if (result && result.ok === false && result.error)
      say(strings.t("status.failed").arg(String(result.error)), "error")
    cacheFile.reload()
    runNext()
  }

  // staleSeconds > 0 skips the pull when one finished that recently; several
  // monitors' bars, and the panel opening, then do not multiply requests.
  function sync(staleSeconds) {
    if (syncProcess.running || authProcess.running) return
    syncProcess.command = ["python3", helperPath, "sync", "--stale", String(staleSeconds || 0)]
    syncProcess.running = true
  }

  function startSignIn() {
    if (!authProcess.running) authProcess.running = true
  }

  function openSetup() {
    // The helper's path is passed as an argument, never spliced into the script.
    Quickshell.execDetached(["xdg-terminal-exec", "-e", "bash", "-c",
      "python3 \"$0\" setup; echo; read -rp 'Press Enter to close… '", helperPath])
    close()
  }

  // ---- Actions
  function submitDraft() {
    if (!currentList) return
    var parsed = Model.parseDraft(draft, today)
    if (!parsed.title) {
      if (draft.trim() !== "") say(strings.t("status.emptyTitle"), "warn")
      return
    }
    if (editing) {
      run(["edit", currentList.id, editingId, parsed.title, parsed.due ? parsed.due : "-"])
      editingId = ""
    } else {
      run(["add", currentList.id, parsed.title].concat(parsed.due ? [parsed.due] : []))
      selectedIndex = 0
      selectedId = ""
    }
    setDraft("")
  }

  function setDraft(text) {
    draft = text
    var c = content()
    if (c && c.addField && c.addField.text !== text) c.addField.text = text
  }

  function toggleRow(row) {
    if (row && currentList) run(["toggle", currentList.id, row.id])
  }

  function startEdit() {
    var row = currentRow()
    if (!row) return
    editingId = row.id
    setDraft(Model.draftFor(row))
    focusField()
  }

  function cancelEdit() {
    if (editing) editingId = ""
    setDraft("")
  }

  function askDelete() {
    var row = currentRow()
    if (row) confirm = { kind: "delete", task: row, count: 1 }
  }

  function askClear() {
    if (doneCount === 0) {
      say(strings.t("status.nothingToClear"), "warn")
      return
    }
    confirm = { kind: "clear", task: null, count: doneCount }
    var c = content()
    if (c) c.forceActiveFocus()
  }

  function answer(yes) {
    var c = confirm
    confirm = null
    if (!yes || !c || !currentList) return
    if (c.kind === "delete") run(["delete", currentList.id, c.task.id])
    else run(["clear", currentList.id])
  }

  function say(text, tone) {
    statusText = text
    statusTone = tone || "ok"
    statusTimer.restart()
  }

  // ---- Labels
  function dueLabel(iso) {
    var d = Model.parseDay(iso)
    if (!d) return ""
    var days = Model.daysUntil(iso, today)
    var locale = Qt.locale(Commons.I18n.formatLocale)
    if (days === 0) return strings.t("due.today")
    if (days === 1) return strings.t("due.tomorrow")
    if (days === -1) return strings.t("due.yesterday")
    if (days > 1 && days < 7) return locale.dayName(d.getDay(), Locale.ShortFormat)
    return d.toLocaleDateString(locale, d.getFullYear() === today.getFullYear() ? "d MMM" : "d MMM yyyy")
  }

  function dueTone(iso) {
    var kind = Model.dueKind(iso, today)
    return kind === "overdue" ? Commons.Color.urgent : kind === "today" ? Commons.Color.accent : dim
  }

  function syncLabel() {
    if (authProcess.running) return strings.t("sync.signingIn")
    if (syncProcess.running) return strings.t("sync.running")
    if (status === "offline")
      return pending > 0 ? strings.tn("sync.offlinePending", pending).arg(Commons.I18n.formatNumber(pending))
                         : strings.t("sync.offline")
    if (pending > 0) return strings.tn("sync.pending", pending).arg(Commons.I18n.formatNumber(pending))
    if (status === "error") return strings.t("sync.error")
    if (!ready) return ""
    var open = 0
    var tasks = currentList.tasks
    for (var i = 0; i < tasks.length; i++) if (tasks[i].status !== "completed") open++
    return strings.tn("meta.open", open).arg(Commons.I18n.formatNumber(open))
  }

  function tooltip() {
    if (!cache || status === "setup" || status === "signedout") return strings.t("tooltip.notConnected")
    if (status === "reauth") return strings.t("tooltip.reauth")
    var out = [strings.tn("tooltip.open", counts.open).arg(Commons.I18n.formatNumber(counts.open))]
    if (counts.overdue > 0) out.push(strings.tn("tooltip.overdue", counts.overdue).arg(Commons.I18n.formatNumber(counts.overdue)))
    if (counts.today > 0) out.push(strings.tn("tooltip.today", counts.today).arg(Commons.I18n.formatNumber(counts.today)))
    if (status === "offline") out.push(strings.t("tooltip.offline"))
    return out.join("\n")
  }

  // ---- Plumbing
  FileView {
    id: cacheFile
    path: root.cachePath
    watchChanges: true
    preload: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.applyCache(text())
  }

  // Background pull, so the count follows what you change on your phone.
  Timer {
    interval: Math.max(1, root.refreshMinutes) * 60000
    repeat: true
    running: root.refreshMinutes > 0 && root.ready && !root.opened
    onTriggered: root.sync(root.refreshMinutes * 60 - 30)
  }

  // Once shortly after the shell starts.
  Timer {
    interval: 8000
    running: root.refreshMinutes > 0
    onTriggered: root.sync(120)
  }

  // While open, pull every minute.
  Timer {
    interval: 60000
    repeat: true
    running: root.opened && root.ready
    onTriggered: root.sync(30)
  }

  // While changes are on their way to Google, watch for them landing.
  Timer {
    interval: 1000
    repeat: true
    running: root.opened && root.pending > 0 && root.status !== "offline"
    onTriggered: cacheFile.reload()
  }

  Timer {
    id: statusTimer
    interval: 4000
    onTriggered: root.statusText = ""
  }

  Process {
    id: commandProcess
    stdout: StdioCollector { id: commandOut; waitForEnd: true }
    onExited: function(exitCode) { root.commandFinished(commandOut.text) }
  }

  Process {
    id: syncProcess
    stdout: StdioCollector { id: syncOut; waitForEnd: true }
    onExited: function(exitCode) {
      cacheFile.reload()
      var result = null
      try { result = JSON.parse(syncOut.text) } catch (e) { result = null }
      if (root.opened && result && result.status === "error" && result.error)
        root.say(strings.t("status.syncFailed").arg(String(result.error)), "error")
    }
  }

  Process {
    id: authProcess
    command: ["python3", root.helperPath, "auth"]
    stdout: StdioCollector { id: authOut; waitForEnd: true }
    onExited: function(exitCode) {
      cacheFile.reload()
      var result = null
      try { result = JSON.parse(authOut.text) } catch (e) { result = null }
      if (result && result.ok) root.say(strings.t("status.signedIn"), "ok")
      else root.say(strings.t("status.signInFailed").arg(result && result.error ? String(result.error) : "?"), "error")
    }
  }

  // ---- Bar icon
  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "\u{F0756}"
    labelText: root.showCount && root.ready && root.counts.open > 0 ? Commons.I18n.formatNumber(root.counts.open) : ""
    active: root.counts.overdue > 0
    tooltipText: root.opened ? "" : root.tooltip()
    onPressed: function(b) {
      if (b === Qt.RightButton) root.sync(0)
      else root.toggle()
    }
  }

  // ---- The panel
  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent && root.ready ? panel.loadedContent.addField : panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(400))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight)

    content: PanelKeyCatcher {
      id: keyCatcher
      property alias addField: addField
      property alias taskList: taskList
      implicitHeight: column.implicitHeight
      anchors.fill: parent
      // The add field owns every key while it has focus.
      blocked: addField.activeFocus

      onMoveRequested: function(dx, dy) {
        if (root.confirming) return
        if (dy !== 0) {
          if (!root.cursorActive) root.focusList(dy > 0 ? 0 : root.rows.length - 1)
          else root.moveCursor(dy)
        } else if (dx !== 0) {
          root.switchList(dx)
        }
      }
      onActivateRequested: {
        if (root.confirming) root.answer(true)
        else if (!root.ready) root.needsSetup ? root.openSetup() : root.needsSignIn ? root.startSignIn() : root.sync(0)
        else root.toggleRow(root.currentRow())
      }
      onCloseRequested: root.confirming ? root.answer(false) : root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onDeleteRequested: if (!root.confirming) root.askDelete()
      onTextKey: function(t, modifiers) {
        if (root.confirming) {
          if (t === "y" || t === "Y") root.answer(true)
          else if (t === "n" || t === "N") root.answer(false)
          return
        }
        if (t === "e") root.startEdit()
        else if (t === "c") root.setShowCompleted(!root.showCompleted)
        else if (t === "C") root.askClear()
        else if (t === "r") root.sync(0)
        else if (t === "o") { Quickshell.execDetached(["xdg-open", "https://tasks.google.com/"]); root.close() }
        else if (t === "a" || t === "i" || t === "n" || t === "/") { root.cursorActive = false; root.focusField() }
      }

      Column {
        id: column
        anchors.fill: parent
        spacing: Style.space(12)

        // ---------- Hero: list name · how many are open
        PanelHero {
          width: parent.width
          foreground: root.fg
          fontFamily: root.fontFamily
          title: root.currentList ? root.currentList.title : strings.t("title")
          meta: root.syncLabel().toUpperCase()
          iconComponent: Text {
            textFormat: Text.PlainText
            text: "\u{F0756}"
            color: root.fg
            font.family: root.fontFamily
            font.pixelSize: Style.font.display
          }
          trailingControl: PanelActionButton {
            visible: root.ready
            iconText: "\u{F04E6}"
            tooltipText: strings.t("action.sync")
            foreground: root.fg
            hoverColor: root.fg
            fontFamily: root.fontFamily
            enabled: !syncProcess.running
            onClicked: root.sync(0)
          }
        }

        // ---------- Lists (←/→ from the list, or click)
        Flow {
          width: parent.width
          spacing: Style.space(6)
          visible: root.lists.length > 1

          Repeater {
            model: root.lists
            Button {
              required property var modelData
              required property int index
              text: modelData.title
              selected: modelData.id === root.listId
              foreground: root.fg
              fontFamily: root.fontFamily
              fontSize: Style.font.caption
              verticalPadding: Style.space(3)
              onClicked: root.pickList(index)
            }
          }
        }

        // ---------- Add (or edit) a task
        Item {
          width: parent.width
          height: addField.implicitHeight
          visible: root.ready

          TextField {
            id: addField
            anchors.fill: parent
            foreground: root.fg
            font.family: root.fontFamily
            placeholderText: root.editing ? strings.t("placeholder.edit") : strings.t("placeholder")
            trailingPadding: duePreview.visible ? duePreview.width + Style.space(12) : 0
            onTextChanged: if (text !== root.draft) root.draft = text
            onActiveFocusChanged: if (activeFocus) root.cursorActive = false

            Keys.onPressed: function(event) {
              var ctrl = (event.modifiers & Qt.ControlModifier) !== 0
              if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                root.submitDraft()
              } else if (event.key === Qt.Key_Escape) {
                if (root.editing || text !== "") root.cancelEdit()
                else root.close()
              } else if (event.key === Qt.Key_Down) {
                root.focusList(0)
              } else if (event.key === Qt.Key_Tab || event.key === Qt.Key_Backtab) {
                root.switchPanel(event.key === Qt.Key_Backtab || (event.modifiers & Qt.ShiftModifier) ? -1 : 1)
              } else if (ctrl && event.key === Qt.Key_R) {
                root.sync(0)
              } else if (ctrl && event.key === Qt.Key_H) {
                root.setShowCompleted(!root.showCompleted)
              } else {
                return
              }
              event.accepted = true
            }
          }

          // The date a trailing @when will set, as you type it
          Rectangle {
            id: duePreview
            visible: root.draft !== "" && root.draftParse.due !== undefined
            anchors.right: parent.right
            anchors.rightMargin: Style.space(8)
            anchors.verticalCenter: parent.verticalCenter
            width: dueText.implicitWidth + Style.space(12)
            height: dueText.implicitHeight + Style.space(4)
            radius: height / 2
            color: Util.alpha(tone, 0.16)
            readonly property color tone: root.draftParse.due ? root.dueTone(root.draftParse.due) : root.dim
            Text {
              id: dueText
              textFormat: Text.PlainText
              anchors.centerIn: parent
              text: root.draftParse.due ? root.dueLabel(root.draftParse.due) : strings.t("due.none")
              color: duePreview.tone
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              font.bold: true
            }
          }
        }

        PanelSeparator {
          foreground: root.fg
          visible: root.ready
        }

        // ---------- Tasks
        ListView {
          id: taskList
          width: parent.width
          height: Math.min(contentHeight, Style.space(420))
          visible: root.ready && root.rows.length > 0
          spacing: Style.space(2)
          clip: true
          boundsBehavior: Flickable.StopAtBounds
          interactive: contentHeight > height
          ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
          model: root.rows

          section.property: "group"
          section.criteria: ViewSection.FullString
          section.delegate: Item {
            required property string section
            width: taskList.width
            height: section === "done" ? doneHeader.implicitHeight + Style.space(10) : 0
            visible: section === "done"
            PanelSectionHeader {
              id: doneHeader
              anchors.bottom: parent.bottom
              anchors.bottomMargin: Style.space(4)
              text: strings.tn("section.done", root.doneCount).arg(Commons.I18n.formatNumber(root.doneCount))
              foreground: root.fg
              fontFamily: root.fontFamily
            }
          }

          delegate: TaskRow {}
        }

        // ---------- Nothing to show, or not connected yet
        Column {
          width: parent.width
          spacing: Style.space(6)
          visible: !root.ready || root.rows.length === 0
          topPadding: Style.space(4)
          bottomPadding: Style.space(4)

          readonly property string kind: root.ready ? "empty"
            : root.needsSetup ? "setup"
            : root.needsSignIn ? (authProcess.running ? "signingIn" : root.status)
            : root.status === "offline" ? "offline"
            : root.status === "error" ? "error"
            : "loading"

          Text {
            textFormat: Text.PlainText
            width: parent.width
            text: parent.kind === "empty"
              ? strings.t("empty.title").arg(root.currentList ? root.currentList.title : "")
              : strings.t("state." + parent.kind + ".title")
            color: root.fg
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            font.bold: true
            wrapMode: Text.Wrap
          }
          Text {
            textFormat: Text.PlainText
            width: parent.width
            visible: text !== ""
            text: parent.kind === "empty"
              ? (root.doneCount > 0 && !root.showCompleted ? strings.t("empty.detailDone") : strings.t("empty.detail"))
              : parent.kind === "error" && root.cache && root.cache.error === "api-disabled"
                ? strings.t("state.apiDisabled.detail")
                : strings.t("state." + parent.kind + ".detail")
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.Wrap
          }
          Item { width: 1; height: Style.space(4); visible: connectButton.visible }
          Button {
            id: connectButton
            visible: root.needsSetup || (root.needsSignIn && !authProcess.running) || root.status === "offline" || root.status === "error"
            text: root.needsSetup ? strings.t("action.setup")
              : root.needsSignIn ? strings.t("action.signIn")
              : strings.t("action.retry")
            iconText: root.needsSetup || root.needsSignIn ? "\u{F02AD}" : "\u{F04E6}"
            bordered: true
            hasCursor: !root.ready
            foreground: root.fg
            fontFamily: root.fontFamily
            onClicked: root.needsSetup ? root.openSetup() : root.needsSignIn ? root.startSignIn() : root.sync(0)
          }
        }

        // ---------- A question, or the status line and keys
        Column {
          width: parent.width
          spacing: Style.space(2)
          visible: root.confirming

          Text {
            textFormat: Text.PlainText
            width: parent.width
            text: !root.confirm ? ""
              : root.confirm.kind === "delete"
                ? strings.t("confirm.delete").arg(root.confirm.task.title || strings.t("untitled"))
                : strings.tn("confirm.clear", root.confirm.count).arg(Commons.I18n.formatNumber(root.confirm.count))
            color: Commons.Color.urgent
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            font.bold: true
            elide: Text.ElideRight
          }
          Text {
            textFormat: Text.PlainText
            width: parent.width
            text: strings.t("confirm.keys")
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.Wrap
          }
        }

        Text {
          textFormat: Text.PlainText
          width: parent.width
          visible: root.statusText !== "" && !root.confirming
          text: root.statusText
          color: root.statusTone === "error" ? Commons.Color.urgent : root.statusTone === "warn" ? Commons.Color.warning : root.fg
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.Wrap
        }

        Text {
          textFormat: Text.PlainText
          width: parent.width
          visible: root.ready && !root.confirming
          text: addField.activeFocus
            ? (root.editing ? strings.t("keys.edit") : strings.t("keys.field"))
            : strings.t("keys.list")
          color: root.faint
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.Wrap
        }
      }
    }
  }

  // One task: checkbox, title (and first line of its notes), due date.
  component TaskRow: CursorSurface {
    id: row
    required property var modelData
    required property int index

    readonly property bool done: modelData.status === "completed"
    readonly property string note: Model.firstLine(modelData.notes)
    readonly property bool rowSelected: root.cursorActive && root.selectedIndex === index

    width: ListView.view ? ListView.view.width : 0
    height: implicitHeight
    implicitHeight: rowContent.implicitHeight + Style.spacing.rowPaddingX
    hasCursor: rowSelected
    current: modelData.id === root.editingId
    foreground: root.fg
    fill: root.hoverFill
    currentFill: root.selectedFill

    MouseArea {
      id: rowMouse
      anchors.fill: parent
      hoverEnabled: true
      acceptedButtons: Qt.LeftButton | Qt.RightButton
      onContainsMouseChanged: if (containsMouse && !root.confirming) {
        root.cursorActive = true
        root.selectedIndex = row.index
        root.selectedId = row.modelData.id
      }
      onClicked: function(mouse) {
        root.cursorActive = true
        root.setSelected(row.index)
        if (mouse.button === Qt.RightButton) root.askDelete()
      }
      onDoubleClicked: root.startEdit()
    }

    Item {
      id: rowContent
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Style.space(8) + row.modelData.depth * Style.space(24)
      anchors.rightMargin: Style.space(10)
      implicitHeight: Math.max(check.implicitHeight, info.implicitHeight, dueTag.implicitHeight)

      Text {
        id: check
        textFormat: Text.PlainText
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        text: row.done ? "\u{F0133}" : "\u{F0130}"
        color: row.done ? Commons.Color.accent : root.fg
        opacity: row.done ? 1 : 0.8
        font.family: root.fontFamily
        font.pixelSize: Style.font.heading

        MouseArea {
          anchors.fill: parent
          anchors.margins: -Style.space(6)
          cursorShape: Qt.PointingHandCursor
          onClicked: root.toggleRow(row.modelData)
        }
      }

      Column {
        id: info
        anchors.left: check.right
        anchors.leftMargin: Style.space(10)
        anchors.right: syncMark.visible ? syncMark.left : (dueTag.visible ? dueTag.left : parent.right)
        anchors.rightMargin: syncMark.visible || dueTag.visible ? Style.space(8) : 0
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(1)

        Text {
          textFormat: Text.PlainText
          width: parent.width
          text: row.modelData.title || strings.t("untitled")
          color: root.fg
          opacity: row.done ? 0.5 : 1
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          font.strikeout: row.done
          font.italic: !row.modelData.title
          elide: Text.ElideRight
        }
        Text {
          textFormat: Text.PlainText
          width: parent.width
          visible: row.note !== "" && !row.done
          text: row.note
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }
      }

      // Not on Google yet
      Text {
        id: syncMark
        textFormat: Text.PlainText
        anchors.right: dueTag.visible ? dueTag.left : parent.right
        anchors.rightMargin: dueTag.visible ? Style.space(6) : 0
        anchors.verticalCenter: parent.verticalCenter
        visible: row.modelData.local === true
        text: "\u{F04E6}"
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
      }

      Rectangle {
        id: dueTag
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        visible: row.modelData.due !== "" && !row.done
        readonly property color tone: root.dueTone(row.modelData.due)
        implicitWidth: dueTagText.implicitWidth + Style.space(12)
        implicitHeight: dueTagText.implicitHeight + Style.space(4)
        width: implicitWidth
        height: implicitHeight
        radius: height / 2
        color: Util.alpha(tone, 0.16)
        Text {
          id: dueTagText
          textFormat: Text.PlainText
          anchors.centerIn: parent
          text: root.dueLabel(row.modelData.due)
          color: dueTag.tone
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
        }
      }
    }
  }
}
