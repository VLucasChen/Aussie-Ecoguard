import { useEffect, useState } from 'react'
import { DEMO } from '../config'
import { samples } from './backend'

type Sample = { id: string; label: string; url: string; thumb: string }

/** A slim notice on every page of the demo build, so nobody mistakes it for the live system. */
export function DemoBanner() {
  if (!DEMO) return null
  return (
    <div className="demo-banner" role="note">
      <strong>Demo</strong> · The backend is simulated in your browser with sample data; the tags, colours and breeds
      come from the real detector.{' '}
      <a href="https://github.com/VLucasChen/Aussie-Ecoguard" target="_blank" rel="noreferrer">
        Code
      </a>{' '}
      ·{' '}
      <a
        href="https://github.com/VLucasChen/Aussie-Ecoguard/blob/main/docs/images/CREDITS.md"
        target="_blank"
        rel="noreferrer"
      >
        Photo credits
      </a>
    </div>
  )
}

/** In the demo, offer sample photos the detector has already seen, since the models do not run in the browser. */
export function DemoSamples({ onPick, only }: { onPick: (file: File) => void; only?: string[] }) {
  const [list, setList] = useState<Sample[]>([])
  useEffect(() => {
    if (DEMO) void samples().then(setList)
  }, [])
  if (!DEMO || !list.length) return null
  const shown = only ? list.filter(s => only.includes(s.label)) : list
  const pick = async (sample: Sample, button: HTMLElement) => {
    const blob = await (await fetch(sample.url)).blob()
    const file = new File([blob], `${sample.label.replace(/\s+/g, '-')}-${sample.id}.jpg`, { type: 'image/jpeg' })
    // Put the file in the form's own file input too, so its "required" check passes and it shows the name.
    const input = button.closest('form')?.querySelector<HTMLInputElement>('input[type=file]')
    if (input) {
      const list = new DataTransfer()
      list.items.add(file)
      input.files = list.files
    }
    onPick(file)
  }
  return (
    <div className="demo-samples">
      <span className="small">Or use a sample photo:</span>
      {shown.map(s => (
        <button
          type="button"
          key={s.id}
          className="demo-sample"
          onClick={event => void pick(s, event.currentTarget)}
          title={`Use the sample ${s.label} photo`}
        >
          <img src={s.thumb} alt="" />
          <span>{s.label}</span>
        </button>
      ))}
    </div>
  )
}
