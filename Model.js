.pragma library

// Pure helpers for the tasks popup and bar widget. No QML types in here, so
// they can be tested with plain node (tests/model.test.js).

var DAY_WORDS = {
  sun: 0, sunday: 0, mon: 1, monday: 1, tue: 2, tues: 2, tuesday: 2,
  wed: 3, weds: 3, wednesday: 3, thu: 4, thur: 4, thurs: 4, thursday: 4,
  fri: 5, friday: 5, sat: 6, saturday: 6
}

function pad(n) { return (n < 10 ? "0" : "") + n }

// A Date as a local calendar day, "YYYY-MM-DD".
function isoDate(d) {
  return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate())
}

function addDays(d, n) {
  var copy = new Date(d.getFullYear(), d.getMonth(), d.getDate())
  copy.setDate(copy.getDate() + n)
  return copy
}

function parseDay(iso) {
  var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "")
  if (!m) return null
  var d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
  return d.getMonth() === Number(m[2]) - 1 ? d : null
}

// Whole days from `today` to `iso` (negative when it has passed).
function daysUntil(iso, today) {
  var d = parseDay(iso)
  if (!d) return null
  var t = new Date(today.getFullYear(), today.getMonth(), today.getDate())
  return Math.round((d - t) / 86400000)
}

// overdue | today | tomorrow | week | later | "" for no due date.
function dueKind(iso, today) {
  var days = daysUntil(iso, today)
  if (days === null) return ""
  if (days < 0) return "overdue"
  if (days === 0) return "today"
  if (days === 1) return "tomorrow"
  if (days < 7) return "week"
  return "later"
}

// A trailing "@when" on a new or edited task sets its due date:
// @today @tod, @tomorrow @tom @tmr, @mon … @sun (the next one, today
// included), @2026-12-24, @12-24 (this year, or next if it has passed),
// and @none to clear it. Anything else stays part of the title.
// Returns { title, due } where due is "" (none), or undefined when the text
// carried no @when at all.
function parseDraft(text, today) {
  var s = String(text || "").replace(/\s+$/, "")
  var m = /(^|\s)@([A-Za-z0-9-]+)$/.exec(s)
  if (!m) return { title: s.trim(), due: undefined }
  var word = m[2].toLowerCase()
  var due = whenWord(word, today)
  if (due === null) return { title: s.trim(), due: undefined }
  return { title: s.slice(0, m.index).trim(), due: due }
}

function whenWord(word, today) {
  if (word === "none" || word === "nodue") return ""
  if (word === "today" || word === "tod") return isoDate(today)
  if (word === "tomorrow" || word === "tom" || word === "tmr") return isoDate(addDays(today, 1))
  if (DAY_WORDS.hasOwnProperty(word)) {
    var ahead = (DAY_WORDS[word] - today.getDay() + 7) % 7
    return isoDate(addDays(today, ahead))
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(word)) return parseDay(word) ? word : null
  var md = /^(\d{1,2})-(\d{1,2})$/.exec(word)
  if (md) {
    var y = today.getFullYear()
    var candidate = y + "-" + pad(Number(md[1])) + "-" + pad(Number(md[2]))
    if (!parseDay(candidate)) return null
    if (daysUntil(candidate, today) < 0) candidate = (y + 1) + "-" + candidate.slice(5)
    return parseDay(candidate) ? candidate : null
  }
  return null
}

// What the edit line shows for an existing task: its title plus its due date
// in the same @ form, so editing the date is editing text.
function draftFor(task) {
  return task.due ? task.title + " @" + task.due : task.title
}

function byPosition(a, b) {
  // Tasks added here but not yet sent have no position; Google puts new tasks
  // at the top, so they go first, newest first (the order they were inserted).
  if (a.position === b.position) return a._i - b._i
  if (a.position === "") return -1
  if (b.position === "") return 1
  return a.position < b.position ? -1 : 1
}

// The rows the popup shows for one list: open tasks in Google's order with
// subtasks under their parent, then (optionally) completed ones, newest first.
function arrange(tasks, showCompleted) {
  var open = [], done = []
  for (var i = 0; i < tasks.length; i++) {
    var t = shallow(tasks[i])
    t._i = i
    if (t.status === "completed") done.push(t)
    else open.push(t)
  }
  var openIds = {}
  for (i = 0; i < open.length; i++) openIds[open[i].id] = true
  var top = [], children = {}
  for (i = 0; i < open.length; i++) {
    var p = open[i].parent
    if (p && openIds[p]) (children[p] = children[p] || []).push(open[i])
    else top.push(open[i])
  }
  top.sort(byPosition)
  var rows = []
  for (i = 0; i < top.length; i++) {
    top[i].depth = 0
    top[i].group = "open"
    rows.push(top[i])
    var kids = (children[top[i].id] || []).sort(byPosition)
    for (var k = 0; k < kids.length; k++) {
      kids[k].depth = 1
      kids[k].group = "open"
      rows.push(kids[k])
    }
  }
  if (showCompleted) {
    done.sort(function(a, b) { return a.completed === b.completed ? a._i - b._i : (a.completed < b.completed ? 1 : -1) })
    for (i = 0; i < done.length; i++) {
      done[i].depth = 0
      done[i].group = "done"
      rows.push(done[i])
    }
  }
  return rows
}

function shallow(o) {
  var copy = {}
  for (var k in o) copy[k] = o[k]
  return copy
}

function completedCount(tasks) {
  var n = 0
  for (var i = 0; i < tasks.length; i++) if (tasks[i].status === "completed") n++
  return n
}

// Totals across every list, for the bar.
function counts(lists, today) {
  var c = { open: 0, overdue: 0, today: 0 }
  for (var i = 0; i < (lists || []).length; i++) {
    var tasks = lists[i].tasks || []
    for (var j = 0; j < tasks.length; j++) {
      if (tasks[j].status === "completed") continue
      c.open++
      var kind = dueKind(tasks[j].due, today)
      if (kind === "overdue") c.overdue++
      else if (kind === "today") c.today++
    }
  }
  return c
}

// Which list to show: the one picked before if it still exists, else the first.
function listIndex(lists, id) {
  for (var i = 0; i < (lists || []).length; i++) if (lists[i].id === id) return i
  return 0
}

// Where the cursor goes after the rows change: stay on the same task; if it
// has gone, stay at the same place in the list.
function reselect(rows, id, previousIndex) {
  if (rows.length === 0) return 0
  if (id) for (var i = 0; i < rows.length; i++) if (rows[i].id === id) return i
  return Math.max(0, Math.min(previousIndex, rows.length - 1))
}

// Rows compared without volatile fields, so an unchanged reload keeps the
// list's delegates and scroll position.
function signature(rows) {
  var out = []
  for (var i = 0; i < rows.length; i++) {
    var r = rows[i]
    out.push([r.id, r.title, r.status, r.due, r.depth, r.group, r.local ? 1 : 0, r.notes.length].join("|"))
  }
  return out.join("\n")
}

function firstLine(text) {
  var s = String(text || "")
  var n = s.indexOf("\n")
  return n < 0 ? s : s.slice(0, n)
}
