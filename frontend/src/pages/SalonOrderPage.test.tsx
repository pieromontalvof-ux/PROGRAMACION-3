import {cleanup, fireEvent, render, screen, within} from '@testing-library/react'
import {MemoryRouter, Route, Routes} from 'react-router-dom'
import {afterEach, expect, it, vi} from 'vitest'
import {salonApi} from '../services/salonService'
import {SalonOrderPage} from './SalonOrderPage'

vi.mock('../services/salonService', ()=>({salonApi:vi.fn()}))
const api=vi.mocked(salonApi)

afterEach(()=>{
  cleanup()
  api.mockReset()
})

it('muestra un pedido vacío y habilita Enviar al tocar una tarjeta', async()=>{
  api.mockImplementation(async(ruta)=>{
    if(ruta==='me')return {local:'Miraflores',usuario:'Carlos',perfil:2}
    if(ruta==='carta')return {promociones:[],productos:[
      {id:1,nombre:'Chimay Roja',precio:42,id_categoria:1,categoria:'Botellas importadas',grupo:null},
    ]}
    if(ruta==='mesas/M01/pedido')return {mesa:'M01',version:1,id_borrador:null,puede_editar:true,lineas:[],total:0}
    throw new Error('Ruta inesperada: '+ruta)
  })
  render(<MemoryRouter initialEntries={['/salon/mesa/M01']}>
    <Routes><Route path="/salon/mesa/:mesa" element={<SalonOrderPage/>}/></Routes>
  </MemoryRouter>)
  const pedido=await screen.findByRole('complementary',{name:'Pedido · M01'})
  const enviar=within(pedido).getByRole<HTMLButtonElement>('button',{name:'Enviar'})
  const pagar=within(pedido).getByRole<HTMLButtonElement>('button',{name:'Pagar'})
  expect(within(pedido).getByText('Todavía no hay productos')).toBeTruthy()
  expect(enviar.disabled).toBe(true)
  expect(pagar.disabled).toBe(true)
  fireEvent.click(screen.getByRole('button',{name:/Chimay Roja/}))
  expect(within(pedido).queryByText('Todavía no hay productos')).toBeNull()
  expect(within(pedido).getByText('1 unidad por enviar')).toBeTruthy()
  expect(enviar.disabled).toBe(false)
  expect(pagar.disabled).toBe(true)
})
