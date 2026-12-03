import { Fragment, type PointerEvent } from 'react'
import './SalonMap.css'

export interface ElementoSalon {codigo:string;tipo:'mesa'|'puesto'|'barra';x:number;y:number;ancho:number;alto:number}
export interface DistribucionSalon {version:number;elementos:ElementoSalon[]}

interface SalonMapProps {
  elementos: ElementoSalon[]
  ocupadas?: string[]
  seleccion?: string | null
  onSelect: (codigo: string) => void
  onMove?: (codigo: string, x: number, y: number) => void
  onResize?: (codigo: string, ancho: number, alto: number) => void
}

const flechas: Record<string, [number, number]> = {
  ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1],
}
const limitar = (valor: number, minimo: number, maximo: number) => Math.min(maximo, Math.max(minimo, valor))

export function SalonMap({ elementos, seleccion, onSelect, onMove, onResize, ocupadas = [] }: SalonMapProps) {
  const editable = Boolean(onMove || onResize)

  function arrastrar(event: PointerEvent<HTMLButtonElement>, actualizar: (dx: number, dy: number) => void) {
    if (event.button !== 0 || !event.isPrimary) return
    const control = event.currentTarget
    const plano = control.parentElement!.getBoundingClientRect()
    const { clientX, clientY, pointerId } = event
    control.setPointerCapture(pointerId)
    control.onpointermove = movimiento => {
      if (movimiento.pointerId === pointerId) {
        actualizar((movimiento.clientX - clientX) / plano.width * 100, (movimiento.clientY - clientY) / plano.height * 100)
      }
    }
    control.onlostpointercapture = () => {
      control.onpointermove = null
      control.onlostpointercapture = null
    }
  }

  function redimensionar(elemento: ElementoSalon, dx: number, dy: number, desdeTeclado = false) {
    const ancho = limitar(elemento.ancho + dx, 4, 100 - elemento.x)
    const alto = limitar(elemento.alto + dy, 4, 100 - elemento.y)
    if (!desdeTeclado || ancho !== elemento.ancho || alto !== elemento.alto) onResize?.(elemento.codigo, ancho, alto)
  }

  return <div className={`salon-map ${editable ? 'salon-map--editing' : ''}`} aria-label="Distribución del salón">
    {elementos.map(elemento => {
      const { codigo, tipo, x, y, ancho, alto } = elemento
      const ocupada = ocupadas.includes(codigo)
      const seleccionado = seleccion === codigo
      return <Fragment key={codigo}>
        <button type="button" className={`salon-map-item salon-map-${tipo} ${ocupada ? 'salon-map-occupied' : ''}`}
          aria-pressed={seleccionado} aria-label={!editable && tipo !== 'barra' ? `${codigo}, ${ocupada ? 'ocupada' : 'libre'}` : undefined}
          disabled={!editable && tipo === 'barra'} style={{ left: `${x}%`, top: `${y}%`, width: `${ancho}%`, height: `${alto}%` }}
          onPointerDown={event => {
            if (onMove) arrastrar(event, (dx, dy) => {
              onSelect(codigo)
              onMove(codigo, limitar(x + dx, 0, 100 - ancho), limitar(y + dy, 0, 100 - alto))
            })
          }}
          onKeyDown={event => {
            const delta = flechas[event.key]
            if (!onMove || !delta) return
            event.preventDefault()
            onSelect(codigo)
            onMove(codigo, limitar(x + delta[0], 0, 100 - ancho), limitar(y + delta[1], 0, 100 - alto))
          }}
          onClick={() => onSelect(codigo)}>
          {tipo === 'mesa' && <span className="salon-map-chairs" aria-hidden="true"><i/><i/><i/><i/></span>}
          <span className="salon-map-surface">{codigo}{ocupada && tipo === 'mesa' && <small>Ocupada</small>}</span>
        </button>
        {onResize && seleccionado && <button type="button" className="salon-map-resize"
          aria-label={`Cambiar tamaño de ${codigo}`} title="Arrastra o usa las flechas para cambiar el tamaño"
          style={{ left: `${x + ancho}%`, top: `${y + alto}%` }}
          onPointerDown={event => arrastrar(event, (dx, dy) => redimensionar(elemento, dx, dy))}
          onKeyDown={event => {
            const delta = flechas[event.key]
            if (!delta) return
            event.preventDefault()
            redimensionar(elemento, ...delta, true)
          }} />}
      </Fragment>
    })}
  </div>
}
