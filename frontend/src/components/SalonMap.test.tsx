import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { SalonMap } from './SalonMap'

it('resizes the selected table with the corner control and respects the map boundary', () => {
  const onResize = vi.fn()
  render(<SalonMap elementos={[{ codigo: 'M01', tipo: 'mesa', x: 88, y: 10, ancho: 12, alto: 8 }]}
    seleccion="M01" onSelect={vi.fn()} onResize={onResize} />)

  const handle = screen.getByRole('button', { name: 'Cambiar tamaño de M01' })
  fireEvent.keyDown(handle, { key: 'ArrowRight' })
  expect(onResize).not.toHaveBeenCalled()
  fireEvent.keyDown(handle, { key: 'ArrowDown' })
  expect(onResize).toHaveBeenCalledWith('M01', 12, 9)
})
