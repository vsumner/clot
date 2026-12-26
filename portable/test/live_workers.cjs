"use strict"

const assert = require("node:assert/strict")
const fs = require("node:fs")
const {createRequire} = require("node:module")
const path = require("node:path")
const {isMainThread, parentPort, threadId, workerData, Worker} = require("node:worker_threads")
const owners = ["lib", "binding"]
const mark = Symbol.for("clot.test.loadedBy")

function inspect({key, app}) {
  const fromApp = createRequire(path.join(fs.realpathSync(app), "index.js"))
  const result = fromApp("./")
  const cells = owners.map((owner, i) => {
    const consumer = createRequire(fromApp.resolve("@zone/" + owner))
    const reader = createRequire(consumer.resolve("reader"))
    const id = consumer.resolve("provider")
    const peer = reader("provider")
    assert.equal(reader.resolve("provider"), id)
    assert.equal(result[i].reader.peer, peer)
    assert.equal(result[i].own, peer)
    const entry = require.cache[id]
    const seen = entry[mark] !== undefined
    entry[mark] = key
    if (typeof peer === "object") {
      assert.equal(peer.visits.length > 0, seen)
      peer.visits.push(key)
    }
    return {owner, id, edit:result[i].reader.edit, provider:peer.tag ?? peer, seen}
  })
  assert.notEqual(cells[0].id, cells[1].id)
  return {key, cells, threadId}
}

function isolated(job) {
  return new Promise((resolve, reject) => {
    const worker = new Worker(__filename, {workerData:job})
    let once
    worker.on("message", message => { once = message })
    worker.on("error", reject)
    worker.on("exit", code => {
      if (code !== 0 || !once) reject(new Error("Node worker failed"))
      else resolve(once)
    })
  })
}

async function main() {
  const jobs = JSON.parse(fs.readFileSync(0, "utf8"))
  const common = jobs.map(inspect)
  const split = []
  for (let i = 0; i < jobs.length; i += 4) {
    split.push(...await Promise.all(jobs.slice(i, i + 4).map(isolated)))
  }
  assert.equal(new Set(split.map(x => x.threadId)).size, jobs.length)
  assert(split.every(x => x.threadId > 0))
  for (let i = 0; i < jobs.length; i++) {
    assert.equal(split[i].key, common[i].key)
    assert.deepEqual(split[i].cells, common[i].cells.map(cell => ({...cell, seen:false})))
  }
  const cells = common.flatMap(x => x.cells)
  const paths = new Set(cells.map(x => x.id)).size
  const shared = cells.filter(x => x.seen).length
  assert.equal(shared, cells.length - paths)
  console.log(JSON.stringify({workers:split.length, loads:cells.length, paths, sharedCacheHits:shared,
    workerCacheHits:split.flatMap(x => x.cells).filter(x => x.seen).length}))
}

if (isMainThread) main().catch(error => { console.error(error); process.exitCode = 1 })
else parentPort.postMessage(inspect(workerData))
