import {fireEvent, render, screen, within} from '@testing-library/react'
import {MemoryRouter, Route, Routes} from 'react-router-dom'
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest'
import {salonApi} from '../services/salonService'
import {SalonPage} from './SalonPage'

vi.mock('../services/salonService', () => ({salonApi: vi.fn()}))

const api = vi.mocked(salonApi)
const fecha = '2026-12-02T12:00:00Z'
const mesas = [
  {mesa:'M01', id_usuario:5, usuario:'Carlos Rodríguez', desde:fecha},
  {mesa:'M02', id_usuario:6, usuario:'Ana', desde:fecha},
]
const elementos = mesas.map(({mesa}, indice)=>({
  codigo:mesa, tipo:'mesa', x:10+indice*25, y:25, ancho:20, alto:15,
}))

function abrirSalon() {
  render(<MemoryRouter initialEntries={['/salon']}>
    <Routes>
      <Route path="/salon" element={<SalonPage/>}/>
      <Route path="/salon/mesa/:mesa" element={<h1>Pedido abierto</h1>}/>
    </Routes>
  </MemoryRouter>)
}

describe('Plano del salón', ()=>{
  beforeEach(()=>{
    sessionStorage.setItem('salon_token','sesion-de-prueba')
    api.mockImplementation(async(path)=>{
      if(path==='me')return {usuario:'Carlos',local:'Barranco',id_usuario:5,perfil:4}
      if(path==='distribucion')return {version:1,elementos}
      if(path==='estado-mesas')return {mesas}
      if(path==='mesas/M01/cuenta')return {total:68.9}
      throw new Error('Petición inesperada: '+path)
    })
  })

  afterEach(()=>{
    sessionStorage.removeItem('salon_token')
    api.mockReset()
  })

  it('muestra el detalle de la selección y abre el pedido desde Mis mesas', async()=>{
    abrirSalon()
    fireEvent.click(await screen.findByRole('button',{name:'M01, ocupada'}))
    const detalle = screen.getByRole('complementary',{name:'Detalle de la mesa'})
    expect(within(detalle).getByRole('heading',{name:'Mesa M01'})).toBeTruthy()
    expect(await within(detalle).findByText(/68\.90/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button',{name:'Listar mesas'}))
    const dialogo = await screen.findByRole('dialog',{name:'Mis mesas'})
    expect(within(dialogo).getByText('1 mesa a tu cargo')).toBeTruthy()
    expect(within(dialogo).queryByText('M02')).toBeNull()
    fireEvent.click(within(dialogo).getByRole('button',{name:'Ver pedido'}))
    expect(await screen.findByRole('heading',{name:'Pedido abierto'})).toBeTruthy()
  })

  it('mantiene el acceso de un miembro limitado a sus pedidos', async()=>{
    abrirSalon()
    fireEvent.click(await screen.findByRole('button',{name:'M02, ocupada'}))
    const detalle = screen.getByRole('complementary',{name:'Detalle de la mesa'})
    expect(within(detalle).getByText('Solo su responsable puede abrir el pedido.')).toBeTruthy()
    expect(within(detalle).queryByRole('button',{name:'Ver pedido'})).toBeNull()
    expect(api.mock.calls.some(([path])=>path==='mesas/M02/cuenta')).toBe(false)
  })
})
