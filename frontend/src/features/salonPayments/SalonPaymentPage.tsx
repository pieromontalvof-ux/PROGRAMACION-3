import {useEffect, useRef, useState} from 'react'
import {useNavigate, useParams} from 'react-router-dom'
import {CreditCard, Banknote, ReceiptText, CheckCircle2, Contact, Save, Search} from 'lucide-react'
import {salonApi} from '../../services/salonService'
import { useAuth } from '../../context/authState'
import {documentNames, money, resumenReposiciones, type Receipt, type ReceiptLine} from './receipt'
import './SalonPaymentPage.css'
import {documentosCliente, personaDelDocumento, rucConsistente, type TipoDocumentoCliente} from './documentosCliente'
import {FactApiPanel, FactApiProgress} from '../../components/FactApiPanel'
import {FactApiPreviewPane} from '../../components/FactApiPdfPreview'

interface Customer {id_cliente:string; nombre:string; numero_documento:string; tipo_documento:string; tipo_persona:string; email?:string|null; telefono?:string|null; direccion?:string|null}

interface Account {
  local:string; usuario:string; mesa:string; revision:string; total:number
  id_borrador:number|null; lineas:ReceiptLine[]
}

export function SalonPaymentPage() {
  const {mesa, id}=useParams()
  return <PaymentWorkspace key={`${mesa ?? ''}:${id ?? ''}`} mesa={mesa} id={id}/>
}

function PaymentWorkspace({mesa,id}:{mesa?:string;id?:string}) {
  const navigate=useNavigate()
  const {logout}=useAuth()
  const [account,setAccount]=useState<Account|null>(null)
  const [receipt,setReceipt]=useState<Receipt|null>(null)
  const receiptDialog=useRef<HTMLDialogElement>(null)
  const [previewTarget,setPreviewTarget]=useState<HTMLDivElement|null>(null)
  const [type,setType]=useState('BOLETA')
  const [method,setMethod]=useState('')
  const [previewFormat,setPreviewFormat]=useState<'A4'|'80mm'>('A4')
  const [document,setDocument]=useState('')
  const [tipoDocumento,setTipoDocumento]=useState<TipoDocumentoCliente>('DNI')
  const formatoDocumento=documentosCliente[tipoDocumento]
  const formatoCompleto = new RegExp(`^${formatoDocumento.patron}$`).test(document)
  const rucIncorrecto = tipoDocumento === 'RUC' && formatoCompleto && !rucConsistente(document)
  const [customer,setCustomer]=useState('')
  const [email,setEmail]=useState('')
  const [telefono,setTelefono]=useState('')
  const [direccion,setDireccion]=useState('')
  const [selectedCustomer,setSelectedCustomer]=useState<string|null>(null)
  const [customers,setCustomers]=useState<Customer[]>([])
  const [personType,setPersonType]=useState('NATURAL')
  const personaDetectada=personaDelDocumento(tipoDocumento,document)
  const consultaIdentidad=tipoDocumento==='DNI'||tipoDocumento==='RUC'
  const [customerBusy,setCustomerBusy]=useState(false)
  const [customerNotice,setCustomerNotice]=useState('')
  const [directoryReady,setDirectoryReady]=useState(false)
  const [identityReady,setIdentityReady]=useState(false)
  const identityRequest=useRef(0)
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const submitting=useRef(false)
  const key=useRef(crypto.randomUUID())
  useEffect(()=>{
    const dialog=receiptDialog.current
    if(receipt&&!id&&dialog&&!dialog.open){
      if(typeof dialog.showModal==='function')dialog.showModal()
      else dialog.setAttribute('open','')
    }
  },[receipt,id])
  useEffect(()=>{
    const controller=new AbortController()
    salonApi(id ? `comprobantes/${id}` : `mesas/${mesa}/cuenta`,undefined,'GET',controller.signal)
      .then(data=>{if(!controller.signal.aborted){if(id)setReceipt(data);else setAccount(data)}})
      .catch(e=>{if(!controller.signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[mesa,id])
  useEffect(()=>{if(id)return
    const controller=new AbortController()
    salonApi('clientes/configuracion',undefined,'GET',controller.signal).then(data=>{if(!controller.signal.aborted){setDirectoryReady(data.directorio_disponible);setIdentityReady(!!data.consulta_identidad_externa)}})
      .catch(()=>{})
    return ()=>controller.abort()
  },[id])
  async function searchCustomers(){
    setCustomerBusy(true);setCustomerNotice('')
    try{const data=await salonApi(`clientes?q=${encodeURIComponent(document)}&limit=10`)
      setCustomers(data.clientes);if(!data.clientes.length)setCustomerNotice('No hay clientes registrados con ese documento. Puedes ingresar sus datos y guardarlos.')
    }catch(e){setCustomerNotice(e instanceof Error?e.message:'No se pudo buscar el cliente')}
    finally{setCustomerBusy(false)}
  }
  const contacto={email:email.trim() || null,telefono:telefono.trim() || null,direccion:direccion.trim() || null}
  async function saveCustomer(){
    setCustomerBusy(true);setCustomerNotice('')
    const requestId=++identityRequest.current
    try{
      if(selectedCustomer){
        await salonApi(`clientes/${selectedCustomer}/contacto`,{nombre:customer,...contacto},'PATCH')
      }else{
        const data=await salonApi('clientes',{nombre:customer,tipo_persona:personaDetectada??personType,
          tipo_documento:tipoDocumento,numero_documento:document,...contacto})
        if(requestId===identityRequest.current)setSelectedCustomer(data.id_cliente)
      }
      if(requestId===identityRequest.current){
        setCustomers([])
        setCustomerNotice(selectedCustomer?'Cliente actualizado en el directorio compartido.':'Cliente guardado en el directorio compartido.')
      }
    }catch(e){
      if(requestId!==identityRequest.current)return
      if(!selectedCustomer && e instanceof Error && 'status' in e && e.status===409){
        try{
          const datos=await salonApi<{clientes:Customer[]}>(`clientes?q=${encodeURIComponent(document)}&limit=100`)
          if(requestId!==identityRequest.current)return
          const existente=datos.clientes.find(fila=>fila.numero_documento===document &&
            fila.tipo_documento===tipoDocumento)
          if(existente){
            setSelectedCustomer(existente.id_cliente)
            setPersonType(existente.tipo_persona)
            setEmail(actual=>actual || existente.email || '')
            setTelefono(actual=>actual || existente.telefono || '')
            setDireccion(actual=>actual || existente.direccion || '')
            setCustomers([])
            setCustomerNotice('Este cliente ya existe. Revisa los datos y pulsa Actualizar cliente.')
            return
          }
        }catch{
          if(requestId!==identityRequest.current)return
        }
      }
      setCustomerNotice(e instanceof Error?e.message:'No se pudo guardar el cliente')
    }finally{setCustomerBusy(false)}
  }
  async function lookupIdentity(){
    const requestId=++identityRequest.current
    setCustomerBusy(true);setCustomerNotice('')
    try{
      const data=await salonApi('clientes/consultar-documento',{tipo_documento:tipoDocumento,numero_documento:document})
      if(requestId!==identityRequest.current)return
      setCustomer(data.nombre);setCustomers([])
      if(data.direccion)setDireccion(actual=>actual || data.direccion)
      setCustomerNotice('Datos obtenidos de Factiliza. Revísalos antes de guardar el cliente.')
    }catch(e){if(requestId===identityRequest.current)setCustomerNotice(e instanceof Error?e.message:'No se pudo consultar el documento')}
    finally{setCustomerBusy(false)}
  }
  const ready=account && account.lineas.length>0 && account.id_borrador===null && account.lineas.every(l=>l.enviada)
  async function emit() {
    if(receipt || !ready || !method || submitting.current)return
    submitting.current=true;setBusy(true);setError('')
    try {
      const saved:Receipt=await salonApi(`mesas/${mesa}/emitir`,{clave:key.current,revision:account.revision,
        tipo:type,metodo:method,tipo_documento:tipoDocumento,documento:document,cliente:customer,
        ...(type!=='BOLETA'?{contacto}:{}),...(selectedCustomer?{id_cliente:selectedCustomer}:{})})
      setReceipt(saved)
    }catch(e){setError(e instanceof Error ? e.message : 'No se pudo registrar el cobro')}
    finally{submitting.current=false;setBusy(false)}
  }
  function exit() {
    sessionStorage.removeItem('salon_token');logout();navigate('/login',{replace:true})
  }
  const regresarAlSalon=()=>navigate('/salon',{replace:true})
  const resumenCobro=receipt&&<div className="payment-confirmation">
    <CheckCircle2 aria-hidden="true"/>
    <div><p className="payment-success">Cobro registrado</p>
      <p>Mesa {receipt.mesa} · {receipt.metodo === 'EFECTIVO' ? 'Efectivo' : 'Tarjeta'}{receipt.prueba && ' · Venta simulada'}</p></div>
    <strong>{money(receipt.total)}</strong>
  </div>
  const comprobante=receipt&&<FactApiPanel key={receipt.id} origin="VENTA" source={receipt.id} salon showAvailability showProgress
    previewTarget={previewTarget} autoPreviewFormat={previewFormat} receiptLabel={documentNames[receipt.tipo] ?? 'Comprobante'}/>
  return <main className="salon-payment">
    <header><div><span>Salón · {receipt?.local ?? account?.local ?? ''}</span><h1>{id ? 'Cobro y comprobante' : `Cobrar mesa ${mesa}`}</h1></div>
      <ReceiptText size={30}/></header>
    {error && <p className="payment-error" role="alert">{error}</p>}
    {!account && !receipt && !error && <p role="status">Cargando…</p>}
    {id ? receipt && <section className="payment-receipt payment-receipt-columns">
      <div className="payment-receipt-info">{resumenCobro}{comprobante}</div>
      <FactApiPreviewPane onTarget={setPreviewTarget}/>
    </section> : account && <div className="payment-workspace">
      <form id="payment-form" onSubmit={e=>{e.preventDefault();void emit()}}>
        <fieldset className="payment-document" disabled={busy} aria-labelledby="payment-document-title"><h2 id="payment-document-title" className="payment-band">Tipo de comprobante</h2>
          <div className="payment-choices">{Object.entries(documentNames).map(([value,label])=><button key={value} type="button" aria-pressed={type===value}
            onClick={()=>{identityRequest.current++;setType(value);setTipoDocumento(value==='FACTURA'?'RUC':'DNI');setPersonType('NATURAL');setDocument('');setCustomer('');setEmail('');setTelefono('');setDireccion('');setSelectedCustomer(null);setCustomers([]);setCustomerNotice('')}}>{label}</button>)}</div>
          <p className="payment-note">Después de confirmar el cobro podrás descargar el comprobante de prueba en PDF A4 o ticket de 80 mm.</p>
          <div className="payment-output">
            <div><span>Moneda</span><strong>PEN – Soles</strong></div>
            <label>Vista previa<select value={previewFormat} onChange={e=>setPreviewFormat(e.target.value==='80mm'?'80mm':'A4')}>
              <option value="A4">PDF A4</option><option value="80mm">Ticket (80 mm)</option>
            </select></label>
          </div>
          {type!=='BOLETA' && <div className="payment-customer">
            <h3 className="payment-band">Datos del cliente</h3>
            <div className="payment-contact">
            {type==='BOLETA_ELECTRONICA'&&<label>Tipo de documento<select value={tipoDocumento} onChange={e=>{
              identityRequest.current++;setTipoDocumento(e.target.value as TipoDocumentoCliente);setDocument('')
              setPersonType('NATURAL');setCustomer('');setEmail('');setTelefono('');setDireccion('')
              setSelectedCustomer(null);setCustomers([]);setCustomerNotice('')
            }}>{Object.entries(documentosCliente).map(([codigo, datos])=><option key={codigo} value={codigo}>{datos.etiqueta}</option>)}</select></label>}
            <div><label>{formatoDocumento.etiqueta}<input autoComplete="off" inputMode={formatoDocumento.numerico?'numeric':'text'} required
              aria-describedby={tipoDocumento==='RUC'?'payment-ruc-feedback':undefined} aria-invalid={rucIncorrecto||undefined}
              pattern={formatoDocumento.patron} maxLength={formatoDocumento.maximo} value={document}
              onChange={e=>{identityRequest.current++;setDocument(formatoDocumento.numerico?e.target.value.replace(/\D/g,''):e.target.value)
                setEmail('');setTelefono('');setDireccion('');setSelectedCustomer(null);setCustomers([])}}/></label>
              {tipoDocumento==='RUC'&&<p id="payment-ruc-feedback" role="status"
                className={`payment-note ${rucIncorrecto?'payment-ruc-error':''}`}>
                {formatoCompleto ? (rucIncorrecto ? 'RUC inconsistente. Revisa los dígitos, incluido el último.'
                  : 'RUC consistente. Puedes consultar sus datos.') : 'Ingresa los 11 dígitos del RUC.'}
              </p>}
            </div>
            <label>{tipoDocumento==='RUC' ? 'Razón social' : 'Nombres y apellidos'}<input required maxLength={200} value={customer} onChange={e=>{identityRequest.current++;setCustomer(e.target.value)}}/></label>
            {tipoDocumento==='RUC'&&<label>Tipo de persona<select value={personaDetectada??personType}
                disabled={personaDetectada!==null} onChange={e=>setPersonType(e.target.value)}>
                <option value="NATURAL">Persona natural con RUC</option><option value="JURIDICA">Persona jurídica</option>
              </select></label>}
            </div><div className="payment-contact">
              <label>Correo (opcional)<input inputMode="email" autoComplete="off" maxLength={200} value={email}
                onChange={e=>setEmail(e.target.value)} /></label>
              <label>Celular o teléfono (opcional)<input type="tel" autoComplete="off" maxLength={40} value={telefono}
                onChange={e=>setTelefono(e.target.value)} /></label>
              <label>Dirección (opcional)<input autoComplete="off" maxLength={300} value={direccion}
                onChange={e=>setDireccion(e.target.value)} /></label>

            </div>
            <div className="payment-customer-actions">
              <button type="button" disabled={!directoryReady||customerBusy||!document} onClick={()=>void searchCustomers()}><Search aria-hidden="true"/>Buscar cliente registrado</button>
              {consultaIdentidad&&<button type="button" disabled={!identityReady||customerBusy||!formatoCompleto||rucIncorrecto} onClick={()=>void lookupIdentity()}><Contact aria-hidden="true"/>Consultar DNI/RUC</button>}
              {consultaIdentidad&&!identityReady&&<p className="payment-note">Consulta externa pendiente de configurar el token de Factiliza. Puedes registrar al cliente manualmente.</p>}

              <button type="button" disabled={!directoryReady||customerBusy||!customer||!document} onClick={()=>void saveCustomer()}><Save aria-hidden="true"/>{selectedCustomer?'Actualizar cliente':'Guardar cliente'}</button>
              {!!customers.length&&<ul>{customers.filter(c=>c.tipo_documento===tipoDocumento).map(c=><li key={c.id_cliente}><button type="button" onClick={()=>{setSelectedCustomer(c.id_cliente);setCustomer(c.nombre);setDocument(c.numero_documento);setPersonType(c.tipo_persona);setEmail(c.email ?? '');setTelefono(c.telefono ?? '');setDireccion(c.direccion ?? '');setCustomers([])}}>{c.nombre} ? {c.numero_documento}</button></li>)}</ul>}
              {customerNotice&&<p role="status">{customerNotice}</p>}
            </div>
          </div>}
        </fieldset>

        {!ready && <p role="alert" className="payment-error">La cuenta debe tener productos enviados y ningún borrador pendiente. Regresa a la mesa para revisarla.</p>}
      </form>
      <aside className="payment-account"><h2 className="payment-band">Resumen de la cuenta</h2><h3>Mesa {account.mesa}</h3>
        <div className="payment-items">{account.lineas.filter(line => !line.id_barra_libre).map((line,i)=><article key={line.ids_lineas?.[0] ?? i}><div><strong>{line.cantidad} × {line.nombre}</strong><span>{money(line.cantidad*line.precio)}</span></div>
          {!!line.opciones.length && <small>{line.opciones.map(o=>o.nombre).join(', ')}</small>}
          {line.selecciones_promocion?.map((selection,index)=><small key={index}>Incluye {selection.nombre}{selection.opciones.length ? ` · Salsa: ${selection.opciones.map(o=>o.nombre).join(', ')}`:''}</small>)}
          {resumenReposiciones(line,account.lineas) && <small>Reposiciones: {resumenReposiciones(line,account.lineas)}</small>}
          {line.comentario && <small>{line.comentario}</small>}</article>)}</div>
        <div className="payment-total"><span>Total a pagar</span><strong>{money(account.total)}</strong></div>
      </aside>
    </div>}
    {receipt&&!id&&<dialog ref={receiptDialog} className="payment-receipt-dialog" aria-labelledby="payment-receipt-title"
      onCancel={event=>{event.preventDefault();regresarAlSalon()}}>
      <header className="payment-receipt-heading"><ReceiptText aria-hidden="true"/><h2 id="payment-receipt-title">Comprobante de la venta</h2></header>
      <div className="payment-receipt-content">
        {resumenCobro}
        <div className="payment-receipt-columns">
          <div className="payment-receipt-info">{comprobante}</div>
          <FactApiPreviewPane onTarget={setPreviewTarget}/>
        </div>
        <footer className="payment-dialog-actions"><button className="payment-exit" onClick={exit}>Salir</button>
          <button className="payment-primary" onClick={regresarAlSalon}>Regresar al salón</button></footer>
      </div>
    </dialog>}
    {busy&&!receipt&&<FactApiProgress className="payment-progress" label="Registrando el cobro" value={10}/>}
    <footer>{id ? <><button className="payment-exit" onClick={exit}>Salir</button><button className="payment-primary" onClick={regresarAlSalon}>Regresar al salón</button></>
      : <>{account&&<fieldset className="payment-methods" disabled={busy||!!receipt} aria-labelledby="payment-method-title">
        <strong id="payment-method-title">Método de pago</strong>
        <div className="payment-choices">
          <button type="button" aria-pressed={method==='TARJETA'} onClick={()=>setMethod('TARJETA')}><CreditCard size={23} aria-hidden="true"/>Tarjeta</button>
          <button type="button" aria-pressed={method==='EFECTIVO'} onClick={()=>setMethod('EFECTIVO')}><Banknote size={23} aria-hidden="true"/>Efectivo</button>
        </div>
      </fieldset>}<div className="payment-footer-actions"><button disabled={busy} onClick={()=>navigate(`/salon/mesa/${mesa}`,{replace:true})}>Cancelar</button>
        <button className="payment-primary" type="submit" form="payment-form" disabled={busy||!!receipt||!ready||!method}>{busy ? 'Registrando…' : 'Confirmar cobro'}</button></div></>}</footer>
  </main>
}
