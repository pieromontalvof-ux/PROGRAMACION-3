import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest'
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react'
import {MemoryRouter, Route, Routes} from 'react-router-dom'
import {SalonPaymentPage} from './SalonPaymentPage'
import {salonApi} from '../../services/salonService'

vi.mock('../../services/salonService',()=>({salonApi:vi.fn()}))
vi.mock('../../context/authState',()=>({useAuth:()=>({logout:vi.fn()})}))
const api=vi.mocked(salonApi)
const uuid='f56f07c8-7348-4cc5-8a70-b58a8319967c'
const lineas=[{nombre:'Hamburguesa',cantidad:1,precio:25,enviada:true,comentario:'',opciones:[]}]
const account={local:'Miraflores',usuario:'Ana',mesa:'7',revision:'revision-7',total:25,id_borrador:null,lineas}
const receipt={id:81,numero:'000081',fecha:'2026-11-18T12:00:00Z',tipo:'FACTURA',metodo:'EFECTIVO',documento:'10123456789',cliente:'Ana Perez',local:'Miraflores',mesa:'7',usuario:'Ana',total:25,fiscal:false,lineas}
function open(path='/salon/mesa/7/pagar') {
  render(<MemoryRouter initialEntries={[path]}><Routes>
    <Route path="/salon/mesa/:mesa/pagar" element={<SalonPaymentPage/>}/>
    <Route path="/salon/comprobante/:id" element={<SalonPaymentPage/>}/>
  </Routes></MemoryRouter>)
}
beforeEach(()=>{api.mockReset()})
afterEach(cleanup)

describe('customer directory in salon payment',()=>{
  it('fills identity from the provider without saving the customer automatically',async()=>{
    api.mockImplementation(async(path)=>{
      if(path==='clientes/configuracion')return {configurado:true,directorio_disponible:true,consulta_identidad_externa:true}
      if(path==='mesas/7/cuenta')return account
      if(path==='clientes/consultar-documento')return {nombre:'Cliente de prueba',numero_documento:'00000000',tipo_documento:'DNI',fuente:'Factiliza'}
      throw new Error(`Unexpected request: ${path}`)
    })
    open()
    fireEvent.click(await screen.findByRole('button',{name:'Boleta electrónica'}))
    fireEvent.change(screen.getByLabelText('DNI'),{target:{value:'00000000'}})
    const search=await screen.findByRole('button',{name:'Consultar DNI/RUC'})
    await waitFor(()=>expect((search as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(search)
    await waitFor(()=>expect((screen.getByLabelText('Nombres y apellidos') as HTMLInputElement).value).toBe('Cliente de prueba'))
    expect(api.mock.calls.some(([path])=>path==='clientes')).toBe(false)
  })
  it('saves optional customer contact details separately from payment',async()=>{
    api.mockImplementation(async(path)=>{
      if(path==='clientes/configuracion')return {directorio_disponible:true}
      if(path==='mesas/7/cuenta')return account
      if(path==='clientes'||path===`clientes/${uuid}/contacto`)return {id_cliente:uuid}
      throw new Error(`Unexpected request: ${path}`)
    })
    open()
    fireEvent.click(await screen.findByRole('button',{name:'Boleta electrónica'}))
    fireEvent.change(screen.getByLabelText('DNI'),{target:{value:'12345678'}})
    fireEvent.change(screen.getByLabelText('Nombres y apellidos'),{target:{value:'Ana Prueba'}})
    fireEvent.change(screen.getByLabelText('Correo (opcional)'),{target:{value:'ana@example.org'}})
    const guardar=screen.getByRole('button',{name:'Guardar cliente'})
    await waitFor(()=>expect((guardar as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(guardar)
    const contacto=await screen.findByRole('button',{name:'Actualizar cliente'})
    expect(api).toHaveBeenCalledWith('clientes',expect.objectContaining({email:'ana@example.org',telefono:null,direccion:null}))
    fireEvent.change(screen.getByLabelText('Celular o teléfono (opcional)'),{target:{value:'999888777'}})
    fireEvent.click(contacto)
    await waitFor(()=>expect(api).toHaveBeenCalledWith(`clientes/${uuid}/contacto`,
      {nombre:'Ana Prueba',email:'ana@example.org',telefono:'999888777',direccion:null},'PATCH'))
  })
  it('offers an explicit update after a duplicate document and preserves the edits',async()=>{
    api.mockImplementation(async(path)=>{
      if(path==='clientes/configuracion')return {directorio_disponible:true}
      if(path==='mesas/7/cuenta')return account
      if(path==='clientes')throw Object.assign(new Error('Cliente existente'),{status:409})
      if(path==='clientes?q=12345678&limit=100')return {clientes:[{
        id_cliente:uuid,nombre:'Nombre anterior',numero_documento:'12345678',tipo_documento:'DNI',
        tipo_persona:'NATURAL',email:'anterior@example.org',
      }]}
      if(path===`clientes/${uuid}/contacto`)return {id_cliente:uuid}
      throw new Error(`Unexpected request: ${path}`)
    })
    open()
    fireEvent.click(await screen.findByRole('button',{name:'Boleta electrónica'}))
    fireEvent.change(screen.getByLabelText('DNI'),{target:{value:'12345678'}})
    fireEvent.change(screen.getByLabelText('Nombres y apellidos'),{target:{value:'Nombre corregido'}})
    const crear=screen.getByRole('button',{name:'Guardar cliente'})
    await waitFor(()=>expect((crear as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(crear)
    const actualizar=await screen.findByRole('button',{name:'Actualizar cliente'})
    expect(api.mock.calls.some(([, , method])=>method==='PATCH')).toBe(false)
    fireEvent.click(actualizar)
    await waitFor(()=>expect(api).toHaveBeenCalledWith(`clientes/${uuid}/contacto`,
      {nombre:'Nombre corregido',email:'anterior@example.org',telefono:null,direccion:null},'PATCH'))
  })
  it('selects a stored customer by document and sends the internal UUID with the payment',async()=>{
    api.mockImplementation(async(path)=>{
      if(path==='clientes/configuracion')return {configurado:true,directorio_disponible:true}
      if(path==='mesas/7/cuenta')return account
      if(path==='clientes?q=10123456789&limit=10')return {clientes:[{id_cliente:uuid,nombre:'Ana Perez',numero_documento:'10123456789',tipo_documento:'RUC',tipo_persona:'NATURAL'}]}
      if(path==='mesas/7/emitir'||path==='comprobantes/81')return receipt
      throw new Error(`Unexpected request: ${path}`)
    })
    open()
    fireEvent.click(await screen.findByRole('button',{name:'Factura'}))
    fireEvent.change(screen.getByLabelText('RUC'),{target:{value:'10123456789'}})
    const search=screen.getByRole('button',{name:'Buscar cliente registrado'})
    await waitFor(()=>expect((search as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(search)
    fireEvent.click(await screen.findByRole('button',{name:/Ana Perez.*10123456789/}))
    fireEvent.change(screen.getByLabelText('Dirección (opcional)'),{target:{value:'Calle de prueba'}})
    fireEvent.click(screen.getByRole('button',{name:'Efectivo'}))
    fireEvent.click(screen.getByRole('button',{name:'Confirmar cobro'}))
    await waitFor(()=>expect(api.mock.calls.some(([path])=>path==='mesas/7/emitir')).toBe(true))
    expect(await screen.findByRole('dialog',{name:'Comprobante de la venta'})).toBeTruthy()
    expect(screen.getByRole('heading',{name:'Cobrar mesa 7'})).toBeTruthy()
    const body=api.mock.calls.find(([path])=>path==='mesas/7/emitir')?.[1] as Record<string,unknown>
    expect(body).toMatchObject({id_cliente:uuid,documento:'10123456789',cliente:'Ana Perez',tipo:'FACTURA',metodo:'EFECTIVO',contacto:{direccion:'Calle de prueba'}})
    expect(body.id_cliente).not.toBe(body.documento)
    expect(Object.keys(body)).not.toContain('10123456789')
  })
  it('lets the cashier recover the two formats after a status request fails',async()=>{
    api.mockImplementation(async(path)=>{
      if(path==='clientes/configuracion')return {configurado:false,directorio_disponible:false}
      if(path==='comprobantes/81')return receipt
      throw new Error(`Unexpected request: ${path}`)
    })
    sessionStorage.setItem('salon_token','sesion-de-prueba')
    const fetchStatus = vi.spyOn(globalThis,'fetch').mockRejectedValueOnce(new Error('Sin conexión')).mockResolvedValue(Response.json({
      disponible:true,operaciones:[{id_operacion:'op-81',estado:'COMPLETADO',intentos:1,numero:'F001-81',
        archivos:[{id:'a4',formato:'A4'},{id:'ticket',formato:'80mm'}]}],
    }))
    try {
      open('/salon/comprobante/81')
      expect(await screen.findByText(/Cobro registrado/)).toBeTruthy()
      fireEvent.click(await screen.findByRole('button',{name:'Volver a consultar'}))
      expect(await screen.findByRole('button',{name:'Descargar PDF A4'})).toBeTruthy()
      expect(screen.getByRole('button',{name:'Descargar ticket de 80 mm'})).toBeTruthy()
      expect((screen.getByRole('progressbar',{name:'PDF disponible'}) as HTMLProgressElement).value).toBe(100)
      expect(screen.queryByRole('img',{name:/Comprobante interno/})).toBeNull()
    } finally {
      sessionStorage.removeItem('salon_token')
      fetchStatus.mockRestore()
    }
    expect(screen.queryByRole('button',{name:'Emitir comprobante fiscal'})).toBeNull()
    expect(api.mock.calls.some(([path])=>path.includes('/enviar'))).toBe(false)
  })
  it('shows progress during payment and while the receipt is queued', async()=>{
    let finishPayment!: (value: typeof receipt)=>void
    const pendingPayment = new Promise<typeof receipt>(resolve=>{ finishPayment=resolve })
    api.mockImplementation(async(path)=>{
      if(path==='mesas/7/cuenta')return account
      if(path==='clientes/configuracion')return {directorio_disponible:false}
      if(path==='mesas/7/emitir')return pendingPayment
      throw new Error(`Unexpected request: ${path}`)
    })
    sessionStorage.setItem('salon_token','sesion-de-prueba')
    const fetchStatus = vi.spyOn(globalThis,'fetch').mockResolvedValueOnce(Response.json({
      disponible:true,operaciones:[{id_operacion:'op-81',estado:'PENDIENTE',intentos:0,archivos:[]}],
    }))
    try {
      open()
      fireEvent.click(await screen.findByRole('button',{name:'Efectivo'}))
      const confirm=screen.getByRole('button',{name:'Confirmar cobro'}) as HTMLButtonElement
      fireEvent.click(confirm)
      expect((screen.getByRole('progressbar',{name:'Registrando el cobro'}) as HTMLProgressElement).value).toBe(10)
      expect(confirm.disabled).toBe(true)
      finishPayment(receipt)
      expect((await screen.findByRole('progressbar',{name:'En cola'}) as HTMLProgressElement).value).toBe(40)
      expect(screen.queryByRole('progressbar',{name:'Registrando el cobro'})).toBeNull()
      expect(api.mock.calls.filter(([path])=>path==='mesas/7/emitir')).toHaveLength(1)
    } finally {
      sessionStorage.removeItem('salon_token')
      fetchStatus.mockRestore()
    }
  })
  it('checks the RUC as it is typed before enabling the external lookup', async()=>{
    api.mockImplementation(async(path)=>{
      if(path==='mesas/7/cuenta')return account
      if(path==='clientes/configuracion')return {consulta_identidad_externa:true}
      throw new Error(`Unexpected request: ${path}`)
    })
    open()
    fireEvent.click(await screen.findByRole('button',{name:'Factura'}))
    const field=screen.getByLabelText('RUC')
    const lookup=screen.getByRole('button',{name:'Consultar DNI/RUC'}) as HTMLButtonElement
    fireEvent.change(field,{target:{value:'2060288962'}})
    expect(lookup.disabled).toBe(true)
    fireEvent.change(field,{target:{value:'20602889621'}})
    expect(screen.getByText('RUC inconsistente. Revisa los dígitos, incluido el último.')).toBeTruthy()
    expect(lookup.disabled).toBe(true)
    fireEvent.change(field,{target:{value:'20602889620'}})
    expect(screen.getByText('RUC consistente. Puedes consultar sus datos.')).toBeTruthy()
    await waitFor(()=>expect(lookup.disabled).toBe(false))
    expect(api.mock.calls.some(([path])=>path==='clientes/consultar-documento')).toBe(false)
  })
})
