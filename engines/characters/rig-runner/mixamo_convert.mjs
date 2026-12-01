// mixamo_convert.mjs — convert a private Mixamo FBX library onto the Mesh2Motion human rig.
//
// Reads the Mixamo rest skeleton (data/Mixamo/bones.fbx) and the target human rig
// (dist/assets/human/skeleton.glb), and for each animation clip in data/Mixamo/animation
// emits ~/src/mixamo-clips/<id>.json in the retargeting scheme:
//
//   S_rest[b]  = world rotation of Mixamo bone b in the rest skeleton
//   S[b](t)    = world rotation of b by forward kinematics of the clip
//   T_rest[b]  = world rotation of the target bone in the template's rest
//   T[b](t)    = S[b](t) * S_rest[b]^-1 * T_rest[b]
//   local[b](t)= T[parent(b)](t)^-1 * T[b](t)   (an unmapped parent uses its rest world rotation)
//
// The hips root motion is stored as (world Hips(t) - rest Hips) / (rest Hips height above the feet),
// i.e. a fraction of hip height in world axes. Everything is resampled to 30 fps.
//
// Usage:
//   node mixamo_convert.mjs check                       # rest-pose consistency check
//   node mixamo_convert.mjs convert <file.fbx> [...]    # convert specific clips (writes <id>.json)
//   node mixamo_convert.mjs batch [--workers N]         # convert the whole library, parallel + resumable
//   node mixamo_convert.mjs index                        # rebuild index.json from the emitted clips
//
// Paths can be overridden with the env vars MIXAMO_DIR, TARGET_GLB, OUT_DIR.

import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import { Worker, isMainThread, workerData } from 'node:worker_threads'

const HOME = os.homedir()
const MIXAMO_DIR = process.env.MIXAMO_DIR || path.join(HOME, 'src/Make-It-Animatable/data/Mixamo')
const BONES_FBX = path.join(MIXAMO_DIR, 'bones.fbx')
const ANIM_DIR = path.join(MIXAMO_DIR, 'animation')
const TARGET_GLB = process.env.TARGET_GLB || path.join(HOME, 'src/mesh2motion-app/dist/assets/human/skeleton.glb')
const OUT_DIR = process.env.OUT_DIR || path.join(HOME, 'src/mixamo-clips')
const THREE_PATH = path.join(HOME, 'src/mesh2motion-app/node_modules/three/build/three.module.js')
const FBXLOADER_PATH = path.join(HOME, 'src/mesh2motion-app/node_modules/three/examples/jsm/loaders/FBXLoader.js')
const GLTFLOADER_PATH = path.join(HOME, 'src/mesh2motion-app/node_modules/three/examples/jsm/loaders/GLTFLoader.js')

const FPS = 30
// Motion-based grouping thresholds (hip-height fractions), chosen and recorded in the report.
const AIRBORNE_HIP_RISE = 0.15   // hips rise more than 15% of hip height -> treated as airborne
const TRAVEL_THRESHOLD = 0.15    // total horizontal hip travel below this -> in-place

// ---- bone mapping: Mixamo name (without the "mixamorig" prefix) -> Mesh2Motion target bone ----
function mapToTarget (stripped) {
  let side = null
  let base = stripped
  if (stripped.startsWith('Left')) { side = 'l'; base = stripped.slice(4) }
  else if (stripped.startsWith('Right')) { side = 'r'; base = stripped.slice(5) }
  const plain = { Hips: 'pelvis', Spine: 'spine_01', Spine1: 'spine_02', Spine2: 'spine_03', Neck: 'neck_01', Head: 'head' }
  if (plain[base] !== undefined) return plain[base]
  const sided = { Shoulder: 'clavicle', Arm: 'upperarm', ForeArm: 'lowerarm', Hand: 'hand', UpLeg: 'thigh', Leg: 'calf', Foot: 'foot', ToeBase: 'ball' }
  if (side !== null && sided[base] !== undefined) return `${sided[base]}_${side}`
  const finger = base.match(/^Hand(Thumb|Index|Middle|Ring|Pinky)([123])$/)
  if (finger && side !== null) return `${finger[1].toLowerCase()}_0${finger[2]}_${side}`
  return null // root, leaves (HeadTop_End, *_End, *_04), and anything unknown get no track
}

const readBuffer = p => { const b = fs.readFileSync(p); return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) }
const r4 = v => Math.round(v * 1e4) / 1e4
const qArr = q => [q.x, q.y, q.z, q.w]

// Load the rest skeleton: per-bone rest world quaternions, parent links, and the Hips rest position + height.
async function loadRestSkeleton (THREE, fbxLoader) {
  const root = fbxLoader.parse(readBuffer(BONES_FBX))
  root.updateMatrixWorld(true)
  const byName = new Map()
  root.traverse(o => { if (o.name) byName.set(o.name, o) })
  const bones = {}
  let hipsRestWorld = null
  let minRestY = Infinity
  for (const [name, o] of byName) {
    const wq = o.getWorldQuaternion(new THREE.Quaternion())
    bones[name] = { restWorldQuat: qArr(wq), parent: o.parent && o.parent.isObject3D ? o.parent.name : null }
    const wp = o.getWorldPosition(new THREE.Vector3())
    if (wp.y < minRestY) minRestY = wp.y
    if (name === 'mixamorigHips') hipsRestWorld = [wp.x, wp.y, wp.z]
  }
  const hipHeight = hipsRestWorld[1] - minRestY // rest height of the Hips above the feet
  return { bones, hipsRestWorld, hipHeight }
}

// Load the target rig's rest pose: per-bone rest world + local quaternions and parent links.
async function loadTarget (THREE, gltfLoader) {
  const gltf = await new Promise((resolve, reject) => gltfLoader.parse(readBuffer(TARGET_GLB), '', resolve, reject))
  gltf.scene.updateMatrixWorld(true)
  const bones = {}
  gltf.scene.traverse(o => {
    if (!o.name || (o.isBone !== true && o.isObject3D === false)) return
    if (o.isBone !== true) return
    const wq = o.getWorldQuaternion(new THREE.Quaternion())
    bones[o.name] = {
      restWorldQuat: qArr(wq),
      restLocalQuat: qArr(o.quaternion.clone().normalize()),
      parent: o.parent && o.parent.isObject3D ? o.parent.name : null
    }
  })
  return { bones }
}

// Build the serializable rest/target payload the workers operate on.
function buildPayload (rest, target) {
  const mapped = {} // mixamoName -> { targetName, restWorldQuat, parentMixamo }
  for (const [name, info] of Object.entries(rest.bones)) {
    const t = mapToTarget(name.replace(/^mixamorig/, ''))
    if (t === null) continue
    mapped[name] = {
      targetName: t,
      restWorldQuat: info.restWorldQuat,
      parentMixamo: info.parent,
      parentMapped: info.parent !== null && mapToTarget(info.parent.replace(/^mixamorig/, '')) !== null
    }
  }
  return {
    mapped,
    hipsRestWorld: rest.hipsRestWorld,
    hipHeight: rest.hipHeight,
    target: target.bones // all target bones (we need rest world quats of mapped ones + the unmapped 'root' parent)
  }
}

// The retargeting core. `S` is a Map<mixamoName, THREE.Quaternion> of world rest-frame rotations at one time,
// `hipsWorld` the Hips world position at that time. Returns { local: {mixamoName:[x,y,z,w]}, hips:[dx,dy,dz] }.
function retargetFrame (THREE, payload, S, hipsWorld) {
  const { mapped, hipsRestWorld, hipHeight, target } = payload
  // Pass 1: world-space target rotation for each mapped bone (independent of the others).
  const T = new Map()
  const inv = new THREE.Quaternion()
  const tmp = new THREE.Quaternion()
  for (const [name, info] of Object.entries(mapped)) {
    const s = S.get(name)
    if (!s) continue
    const sRest = new THREE.Quaternion(...info.restWorldQuat).normalize()
    const tRest = new THREE.Quaternion(...target[info.targetName].restWorldQuat).normalize()
    T.set(name, s.clone().multiply(inv.copy(sRest).invert()).multiply(tRest).normalize())
  }
  // Pass 2: local (parent-relative) rotation for each mapped bone.
  const local = {}
  for (const [name, info] of Object.entries(mapped)) {
    const tb = T.get(name)
    if (!tb) continue
    let parentWorld
    if (info.parentMapped) {
      parentWorld = T.get(info.parentMixamo)
    } else {
      const tp = target[info.targetName].parent
      parentWorld = tp !== null && target[tp] ? new THREE.Quaternion(...target[tp].restWorldQuat).normalize() : new THREE.Quaternion(0, 0, 0, 1)
    }
    if (!parentWorld) parentWorld = new THREE.Quaternion(0, 0, 0, 1)
    const l = tmp.copy(parentWorld).invert().multiply(tb).normalize()
    local[name] = [l.x, l.y, l.z, l.w]
  }
  // Hips root motion as a fraction of hip height, in world axes.
  const hips = [
    (hipsWorld.x - hipsRestWorld[0]) / hipHeight,
    (hipsWorld.y - hipsRestWorld[1]) / hipHeight,
    (hipsWorld.z - hipsRestWorld[2]) / hipHeight
  ]
  return { local, hips }
}

// Convert one clip file to its result object (no I/O on the output; caller writes it).
async function convertClip (THREE, fbxLoader, payload, fbxPath) {
  const g = fbxLoader.parse(readBuffer(fbxPath))
  const clip = g.animations && g.animations[0]
  if (!clip) return { skip: 'no animation clip' }
  const quatTrack = clip.tracks.find(t => t.name.endsWith('.quaternion'))
  const frameCount = quatTrack ? quatTrack.times.length : 0
  if (frameCount < 2) return { skip: `only ${frameCount} frame(s)` }

  const byName = new Map()
  g.traverse(o => { if (o.name) byName.set(o.name, o) })
  const hipsBone = byName.get('mixamorigHips')
  if (!hipsBone) return { skip: 'no mixamorigHips bone' }

  const nFrames = Math.max(2, Math.round(clip.duration * FPS) + 1)
  const mixer = new THREE.AnimationMixer(g)
  const action = mixer.clipAction(clip)
  action.play()

  const boneNames = Object.keys(payload.mapped)
  const q = new THREE.Quaternion()
  const v = new THREE.Vector3()
  const S = new Map()
  const framesLocal = [] // per frame: Map<mixamoName,[x,y,z,w]>
  const hipsArr = []
  for (let i = 0; i < nFrames; i++) {
    action.time = i / FPS
    action.paused = false
    mixer.update(0)
    g.updateMatrixWorld(true)
    for (const name of boneNames) {
      const b = byName.get(name)
      if (b) { b.getWorldQuaternion(q); S.set(name, q.clone()) }
      else S.set(name, new THREE.Quaternion(...payload.mapped[name].restWorldQuat).normalize())
    }
    hipsBone.getWorldPosition(v)
    const { local, hips } = retargetFrame(THREE, payload, S, v)
    framesLocal.push(local)
    hipsArr.push(hips)
  }

  const bones = {}
  for (const name of boneNames) {
    const tname = payload.mapped[name].targetName
    const arr = []
    for (const frameLocal of framesLocal) {
      const l = frameLocal[name]
      if (!l) continue
      arr.push(r4(l[0]), r4(l[1]), r4(l[2]), r4(l[3]))
    }
    if (arr.length) bones[tname] = arr
  }
  const hips = []
  for (const h of hipsArr) hips.push(r4(h[0]), r4(h[1]), r4(h[2]))

  // Motion metrics.
  let travel = 0
  let maxHipsY = 0
  for (let i = 0; i < hipsArr.length; i++) {
    const h = hipsArr[i]
    if (h[1] > maxHipsY) maxHipsY = h[1]
    if (i > 0) {
      const p = hipsArr[i - 1]
      travel += Math.hypot(h[0] - p[0], h[2] - p[2])
    }
  }
  const duration = nFrames / FPS
  const airborne = maxHipsY > AIRBORNE_HIP_RISE
  const travelling = travel >= TRAVEL_THRESHOLD
  const base = airborne ? 'airborne' : (travelling ? 'travelling' : 'in-place')
  const group = `${base}-${duration < 3 ? 'short' : 'long'}`

  return { id: path.basename(fbxPath, '.fbx'), duration: r4(duration), fps: FPS, bones, hips: hips, _meta: { travel: r4(travel), group, nFrames } }
}

// ---- rest-pose check: a frame equal to the source rest must reproduce the template rest locals within 1e-3 ----
async function runCheck (THREE, fbxLoader, gltfLoader) {
  const rest = await loadRestSkeleton(THREE, fbxLoader)
  const target = await loadTarget(THREE, gltfLoader)
  const payload = buildPayload(rest, target)

  // Synthesize the rest pose: S[b] = S_rest[b] for every mapped bone.
  const S = new Map()
  for (const [name, info] of Object.entries(payload.mapped)) {
    S.set(name, new THREE.Quaternion(...info.restWorldQuat).normalize())
  }
  const hipsWorld = new THREE.Vector3(...payload.hipsRestWorld)
  const { local } = retargetFrame(THREE, payload, S, hipsWorld)

  let maxComponent = 0
  let maxAngle = 0
  const ref = new THREE.Quaternion()
  const got = new THREE.Quaternion()
  const details = []
  for (const [name, info] of Object.entries(payload.mapped)) {
    const tb = payload.target[info.targetName]
    if (!tb) { details.push(`${name}->${info.targetName}: target bone missing`); continue }
    ref.set(...tb.restLocalQuat).normalize()
    got.set(...local[name]).normalize()
    let dot = Math.abs(ref.x * got.x + ref.y * got.y + ref.z * got.z + ref.w * got.w)
    dot = Math.min(1, dot)
    const angle = 2 * Math.acos(dot)
    // sign-aligned component difference
    let sgn = 1
    if (ref.x * got.x + ref.y * got.y + ref.z * got.z + ref.w * got.w < 0) sgn = -1
    const cd = Math.max(Math.abs(ref.x - sgn * got.x), Math.abs(ref.y - sgn * got.y), Math.abs(ref.z - sgn * got.z), Math.abs(ref.w - sgn * got.w))
    if (cd > maxComponent) maxComponent = cd
    if (angle > maxAngle) maxAngle = angle
    if (cd > 1e-3 || angle > 1e-3) details.push(`${name}->${info.targetName}: comp=${cd.toExponential(2)} angle=${angle.toExponential(2)}`)
  }
  const pass = maxComponent <= 1e-3 && maxAngle <= 1e-3
  console.log(`rest-pose check: ${Object.keys(payload.mapped).length} mapped bones`)
  console.log(`  max sign-aligned component diff: ${maxComponent.toExponential(3)}`)
  console.log(`  max angular diff:                ${maxAngle.toExponential(3)} rad`)
  console.log(`  threshold 1e-3: ${pass ? 'PASS' : 'FAIL'}`)
  if (details.length) { console.log('  offenders:'); for (const d of details.slice(0, 20)) console.log('    ' + d) }
  return { pass, maxComponent, maxAngle, details }
}

// ---- worker: processes a chunk of clips, writing <id>.json, skipping already-done ones ----
function workerMain () {
  const { jobs, payload } = workerData
  import(THREE_PATH).then(async (THREEmod) => {
    const THREE = THREEmod
    const { FBXLoader } = await import(FBXLOADER_PATH)
    const fbxLoader = new FBXLoader()
    const results = []
    for (const job of jobs) {
      const outPath = path.join(OUT_DIR, `${job.id}.json`)
      try {
        if (fs.existsSync(outPath) && isValidClip(outPath, job.id)) { results.push({ id: job.id, status: 'skipped' }); continue }
        const res = await convertClip(THREE, fbxLoader, payload, job.fbxPath)
        if (res.skip) { results.push({ id: job.id, status: 'skipped', reason: res.skip }); continue }
        const doc = { id: res.id, name: `Clip ${String(job.number).padStart(4, '0')}`, duration: res.duration, fps: FPS, bones: res.bones, hips: res.hips }
        const tmp = outPath + '.tmp'
        fs.writeFileSync(tmp, JSON.stringify(doc))
        fs.renameSync(tmp, outPath)
        results.push({ id: job.id, status: 'ok', name: doc.name, duration: res.duration, travel: res._meta.travel, group: res._meta.group, nFrames: res._meta.nFrames })
      } catch (e) {
        results.push({ id: job.id, status: 'error', reason: String(e && e.message || e) })
      }
    }
    process.stdout.write(JSON.stringify({ done: results }) + '\n')
  }).catch(e => { process.stdout.write(JSON.stringify({ done: jobs.map(j => ({ id: j.id, status: 'error', reason: String(e && e.message || e) })) }) + '\n') })
}

function isValidClip (p, id) {
  try {
    const j = JSON.parse(fs.readFileSync(p, 'utf8'))
    return j && j.id === id && j.bones && j.hips && j.fps === FPS && Array.isArray(j.hips) && j.hips.length >= 6
  } catch { return false }
}

// ---- main ----
async function main () {
  const [cmd, ...args] = process.argv.slice(2)
  const THREE = await import(THREE_PATH)
  const { FBXLoader } = await import(FBXLOADER_PATH)
  const { GLTFLoader } = await import(GLTFLOADER_PATH)
  const fbxLoader = new FBXLoader()
  const gltfLoader = new GLTFLoader()
  fs.mkdirSync(OUT_DIR, { recursive: true })

  if (cmd === 'check') {
    await runCheck(THREE, fbxLoader, gltfLoader)
    return
  }

  const rest = await loadRestSkeleton(THREE, fbxLoader)
  const target = await loadTarget(THREE, gltfLoader)
  const payload = buildPayload(rest, target)
  console.error(`rest skeleton: ${Object.keys(payload.mapped).length} mapped bones; hips rest=${payload.hipsRestWorld.map(n => n.toFixed(1)).join(',')} height=${payload.hipHeight.toFixed(2)}`)

  const allIds = fs.readdirSync(ANIM_DIR).filter(f => f.endsWith('.fbx')).sort().map(f => f.replace(/\.fbx$/, ''))
  const numberById = new Map(allIds.map((id, i) => [id, i + 1]))

  if (cmd === 'convert') {
    for (const f of args) {
      const id = path.basename(f, '.fbx')
      const fbxPath = f.startsWith('/') ? f : path.join(ANIM_DIR, f.endsWith('.fbx') ? f : `${f}.fbx`)
      const res = await convertClip(THREE, fbxLoader, payload, fbxPath)
      if (res.skip) { console.log(`SKIP ${id}: ${res.skip}`); continue }
      const doc = { id: res.id, name: `Clip ${String(numberById.get(id) || 0).padStart(4, '0')}`, duration: res.duration, fps: FPS, bones: res.bones, hips: res.hips }
      fs.writeFileSync(path.join(OUT_DIR, `${id}.json`), JSON.stringify(doc))
      console.log(`OK   ${id} -> ${doc.name}  dur=${res.duration}s travel=${res._meta.travel} group=${res._meta.group}`)
    }
    return
  }

  if (cmd === 'batch') {
    const workers = parseInt((args.find(a => a.startsWith('--workers=')) || '').split('=')[1] || String(os.cpus().length), 10)
    const jobs = allIds.map(id => ({ id, fbxPath: path.join(ANIM_DIR, `${id}.fbx`), number: numberById.get(id) }))
    const chunkSize = Math.ceil(jobs.length / workers)
    const chunks = []
    for (let i = 0; i < jobs.length; i += chunkSize) chunks.push(jobs.slice(i, i + chunkSize))

    console.error(`batch: ${jobs.length} clips across ${workers} workers`)
    const t0 = Date.now()
    let doneCount = 0
    const total = jobs.length
    await Promise.all(chunks.map((chunk, ci) => new Promise((resolve, reject) => {
      const w = new Worker(new URL(import.meta.url), { workerData: { jobs: chunk, payload } })
      let buf = ''
      w.stdout.on('data', d => {
        buf += d.toString()
        let idx
        while ((idx = buf.indexOf('\n')) >= 0) {
          const line = buf.slice(0, idx); buf = buf.slice(idx + 1)
          if (!line.trim()) continue
          const msg = JSON.parse(line)
          for (const r of msg.done) { doneCount++; if (doneCount % 100 === 0) console.error(`  ${doneCount}/${total}  (${((Date.now() - t0) / 1000).toFixed(0)}s)  last: ${r.status} ${r.id}`) }
        }
      })
      w.on('error', reject)
      w.on('exit', () => resolve())
    })))
    console.error(`batch done in ${((Date.now() - t0) / 1000).toFixed(0)}s`)
    await rebuildIndex()
    return
  }

  if (cmd === 'index') {
    await rebuildIndex()
    return
  }

  console.error('usage: mixamo_convert.mjs check | convert <file...> | batch [--workers=N] | index')
}

async function rebuildIndex () {
  const files = fs.readdirSync(OUT_DIR).filter(f => f.endsWith('.json') && f !== 'index.json').sort()
  const entries = []
  for (const f of files) {
    try {
      const j = JSON.parse(fs.readFileSync(path.join(OUT_DIR, f), 'utf8'))
      if (!j.id || !j.bones) continue
      // recompute travel/group from the stored hips for consistency
      let travel = 0, maxHipsY = 0
      const h = j.hips
      for (let i = 0; i < h.length; i += 3) {
        if (h[i + 1] > maxHipsY) maxHipsY = h[i + 1]
        if (i > 0) travel += Math.hypot(h[i] - h[i - 3], h[i + 2] - h[i - 1])
      }
      const duration = j.duration
      const airborne = maxHipsY > AIRBORNE_HIP_RISE
      const travelling = travel >= TRAVEL_THRESHOLD
      const base = airborne ? 'airborne' : (travelling ? 'travelling' : 'in-place')
      const group = `${base}-${duration < 3 ? 'short' : 'long'}`
      entries.push({ id: j.id, name: j.name, duration, travel: r4(travel), group })
    } catch { /* ignore */ }
  }
  entries.sort((a, b) => a.name.localeCompare(b.name))
  fs.writeFileSync(path.join(OUT_DIR, 'index.json'), JSON.stringify(entries))
  const counts = {}
  for (const e of entries) counts[e.group] = (counts[e.group] || 0) + 1
  console.log(`index.json: ${entries.length} clips`)
  console.log('groups:', JSON.stringify(counts))
}

if (isMainThread) {
  main().catch(e => { console.error(e); process.exit(1) })
} else {
  workerMain()
}
