// Run with: node --test tests/
const test = require("node:test")
const assert = require("node:assert")
const fs = require("node:fs")
const path = require("node:path")
const vm = require("node:vm")

// Model.js is a QML library; strip the pragma and evaluate it as plain JS.
const src = fs.readFileSync(path.join(__dirname, "..", "Model.js"), "utf8").replace(/^\.pragma.*$/m, "")
const ctx = {}
vm.runInNewContext(src, ctx)
const M = ctx

// Friday 2026-12-11, local time.
const FRI = new Date(2026, 11, 11, 15, 30)

const task = (o) => Object.assign({
  id: "t", title: "x", notes: "", status: "needsAction", due: "", completed: "", parent: "", position: "", local: false,
}, o)

test("parseDraft reads a trailing @when", () => {
  assert.deepEqual(M.parseDraft("Buy milk @today", FRI), { title: "Buy milk", due: "2026-12-11" })
  assert.deepEqual(M.parseDraft("Buy milk @tom", FRI), { title: "Buy milk", due: "2026-12-12" })
  assert.deepEqual(M.parseDraft("Call mum @MON", FRI), { title: "Call mum", due: "2026-12-14" })
  assert.deepEqual(M.parseDraft("Pay rent @fri", FRI), { title: "Pay rent", due: "2026-12-11" })
  assert.deepEqual(M.parseDraft("Pay rent @thursday", FRI), { title: "Pay rent", due: "2026-12-17" })
  assert.deepEqual(M.parseDraft("Gifts @12-24", FRI), { title: "Gifts", due: "2026-12-24" })
  assert.deepEqual(M.parseDraft("Taxes @3-31", FRI), { title: "Taxes", due: "2027-03-31" })
  assert.deepEqual(M.parseDraft("Trip @2027-02-01  ", FRI), { title: "Trip", due: "2027-02-01" })
  assert.deepEqual(M.parseDraft("Trip @none", FRI), { title: "Trip", due: "" })
})

test("parseDraft leaves other @words in the title", () => {
  assert.deepEqual(M.parseDraft("Email @alice", FRI), { title: "Email @alice", due: undefined })
  assert.deepEqual(M.parseDraft("me@today", FRI), { title: "me@today", due: undefined })
  assert.deepEqual(M.parseDraft("Bad @2026-02-30", FRI), { title: "Bad @2026-02-30", due: undefined })
  assert.deepEqual(M.parseDraft("Bad @13-40", FRI), { title: "Bad @13-40", due: undefined })
  assert.deepEqual(M.parseDraft("@today", FRI), { title: "", due: "2026-12-11" })
  assert.deepEqual(M.parseDraft("constructor @hasOwnProperty", FRI).due, undefined)
})

test("draftFor round-trips through parseDraft", () => {
  const t = task({ title: "Dentist", due: "2026-12-20" })
  assert.deepEqual(M.parseDraft(M.draftFor(t), FRI), { title: "Dentist", due: "2026-12-20" })
  assert.strictEqual(M.draftFor(task({ title: "No date" })), "No date")
})

test("dueKind", () => {
  assert.strictEqual(M.dueKind("2026-12-10", FRI), "overdue")
  assert.strictEqual(M.dueKind("2026-12-11", FRI), "today")
  assert.strictEqual(M.dueKind("2026-12-12", FRI), "tomorrow")
  assert.strictEqual(M.dueKind("2026-12-17", FRI), "week")
  assert.strictEqual(M.dueKind("2026-12-18", FRI), "later")
  assert.strictEqual(M.dueKind("", FRI), "")
  assert.strictEqual(M.dueKind("garbage", FRI), "")
})

test("arrange orders by position, subtasks under parents, unsent first", () => {
  const rows = M.arrange([
    task({ id: "b", position: "00000000000000000002" }),
    task({ id: "a", position: "00000000000000000001" }),
    task({ id: "a2", parent: "a", position: "00000000000000000002" }),
    task({ id: "a1", parent: "a", position: "00000000000000000001" }),
    task({ id: "new2", local: true }),
    task({ id: "new1", local: true }),
    task({ id: "orphan", parent: "gone", position: "00000000000000000003" }),
  ], false)
  assert.deepEqual(rows.map((r) => r.id), ["new2", "new1", "a", "a1", "a2", "b", "orphan"])
  assert.deepEqual(rows.map((r) => r.depth), [0, 0, 0, 1, 1, 0, 0])
})

test("arrange hides completed unless asked, newest completed first", () => {
  const tasks = [
    task({ id: "open" }),
    task({ id: "old", status: "completed", completed: "2026-12-01T10:00:00.000Z" }),
    task({ id: "new", status: "completed", completed: "2026-12-10T10:00:00.000Z" }),
    task({ id: "kid", parent: "old", position: "1" }),
  ]
  assert.deepEqual(M.arrange(tasks, false).map((r) => r.id), ["open", "kid"])
  const all = M.arrange(tasks, true)
  assert.deepEqual(all.map((r) => r.id), ["open", "kid", "new", "old"])
  assert.deepEqual(all.map((r) => r.group), ["open", "open", "done", "done"])
  assert.strictEqual(M.completedCount(tasks), 2)
})

test("arrange does not modify its input", () => {
  const tasks = [task({ id: "a" })]
  M.arrange(tasks, true)
  assert.strictEqual(tasks[0].depth, undefined)
})

test("counts across lists", () => {
  const lists = [
    { tasks: [task({ due: "2026-12-01" }), task({ due: "2026-12-11" }), task({ status: "completed", due: "2026-12-01" })] },
    { tasks: [task({}), task({ due: "2026-12-30" })] },
  ]
  assert.deepEqual(M.counts(lists, FRI), { open: 4, overdue: 1, today: 1 })
  assert.deepEqual(M.counts(null, FRI), { open: 0, overdue: 0, today: 0 })
})

test("listIndex and reselect", () => {
  const lists = [{ id: "x" }, { id: "y" }]
  assert.strictEqual(M.listIndex(lists, "y"), 1)
  assert.strictEqual(M.listIndex(lists, "gone"), 0)
  const rows = [{ id: "a" }, { id: "b" }, { id: "c" }]
  assert.strictEqual(M.reselect(rows, "c", 0), 2)
  assert.strictEqual(M.reselect(rows, "gone", 7), 2)
  assert.strictEqual(M.reselect([], "a", 3), 0)
})

test("firstLine", () => {
  assert.strictEqual(M.firstLine("one\ntwo"), "one")
  assert.strictEqual(M.firstLine(""), "")
  assert.strictEqual(M.firstLine(undefined), "")
})
