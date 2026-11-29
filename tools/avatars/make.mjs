// Profile avatars (a cheerful character on a bright square), generated once with DiceBear and
// committed as PNGs in web/public/avatars/1..24.png (served by the API to the web and TV apps).
// Styles: "Fun Emoji" by Davis Uche and "Big Smile" by Ashley Seo — both CC BY 4.0 (credited in Paramètres).
import { createAvatar } from '@dicebear/core'
import { funEmoji, bigSmile } from '@dicebear/collection'
import sharp from 'sharp'
import { mkdirSync } from 'node:fs'

const out = process.argv[2]
mkdirSync(out, { recursive: true })
const BG = ['e50914', '0071eb', 'f5c518', '46d369', '9b59b6', 'ff7f50', '00b5ad', 'e91e63', '3f51b5', 'ff9800', '26a69a', '8d6e63']
// Only happy faces.
const EMOJI = [['cute', 'wideSmile'], ['plain', 'lilSmile'], ['wink', 'tongueOut'], ['shades', 'smileTeeth'], ['love', 'kissHeart'],
  ['stars', 'smileLol'], ['glasses', 'cute'], ['closed', 'smileLol'], ['wink2', 'wideSmile'], ['wink', 'smileLol'], ['plain', 'smileTeeth'],
  ['shades', 'lilSmile']]
let n = 0
async function save(svg) {
  n++
  await sharp(Buffer.from(svg)).resize(320, 320).png({ compressionLevel: 9 }).toFile(`${out}/${n}.png`)
}
for (let i = 0; i < 12; i++) {
  const [eyes, mouth] = EMOJI[i]
  await save(createAvatar(funEmoji, { seed: `mtv-${i}`, backgroundColor: [BG[i]], eyes: [eyes], mouth: [mouth], radius: 0, size: 320 }).toString())
}
for (let i = 0; i < 12; i++) {
  await save(createAvatar(bigSmile, { seed: `mtv-p${i}`, backgroundColor: [BG[(i + 5) % 12]], accessoriesProbability: 0, radius: 0, size: 320 }).toString())
}
console.log('avatars', n)
