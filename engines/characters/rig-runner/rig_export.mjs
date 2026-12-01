// Drives the auto-rig page in headless Chrome and saves a rigged GLB. Usage: node rig_export.mjs <base url> <run> <file> <output.glb> [animation,names]
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import puppeteer from 'puppeteer-core'

const [base, run, file, output, list] = process.argv.slice(2)
const wanted = (list || 'Idle A,Walk,Run,Jump,Fighting Idle,Angry').split(',')
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))
const downloads = fs.mkdtempSync(path.join(os.tmpdir(), 'rig-'))
const browser = await puppeteer.launch({ executablePath: process.env.CHROME_PATH || '/usr/bin/google-chrome', headless: 'new', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'], defaultViewport: { width: 1500, height: 950 }, protocolTimeout: 280000 })
try {
  const page = await browser.newPage()
  await (await page.createCDPSession()).send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: downloads })
  await page.goto(`${base}/rig/create.html?model=${encodeURIComponent(`../runs/${run}/${file}`)}`)
  await page.waitForFunction(() => /Auto-rig(ged| failed)/.test(document.querySelector('#autorig-status')?.textContent || ''), { timeout: 120000 })
  const status = await page.$eval('#autorig-status', e => e.textContent)
  if (status.includes('failed')) throw new Error(status)
  await sleep(1000)
  await page.click('#action_bind_pose')
  await page.waitForFunction(() => document.querySelectorAll('#animations-items > *').length > 3, { timeout: 120000 })
  await sleep(1500)
  const result = await page.evaluate(names => {
    const items = [...document.querySelectorAll('#animations-items > *')]
    const found = []
    for (const name of names) {
      const item = items.find(e => e.textContent.trim() === name)
      if (item) { item.querySelector('input[type=checkbox]').click(); found.push(name) }
    }
    return { found, all: items.map(e => e.textContent.trim()) }
  }, wanted)
  console.log('animations', result.found.join(', '), '| missing', wanted.filter(n => !result.found.includes(n)).join(', ') || 'none')
  if (process.env.RIG_LIST) console.log(result.all.filter(n => /idle|walk|run|jump/i.test(n)).join(' | '))
  await sleep(1000)
  await page.click('#export-button')
  let saved
  for (let i = 0; i < 240 && !saved; i++) {
    await sleep(500)
    saved = fs.readdirSync(downloads).find(n => n.endsWith('.glb'))
  }
  if (!saved) throw new Error('The rigged file was never exported.')
  await sleep(1500)
  fs.mkdirSync(path.dirname(output), { recursive: true })
  fs.copyFileSync(path.join(downloads, saved), output)
  console.log('saved', output, fs.statSync(output).size)
} finally {
  await browser.close()
  fs.rmSync(downloads, { recursive: true, force: true })
}
