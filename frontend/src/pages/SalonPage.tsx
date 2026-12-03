import {useEffect,useRef,useState} from 'react'
import {useNavigate} from 'react-router-dom'
import {Armchair, ChartNoAxesColumnIncreasing, ChevronRight, CircleUserRound, Clock, Info, List, LogOut, Move, ReceiptText, UserRound, UsersRound, X} from 'lucide-react'
import {SalonMap,type DistribucionSalon} from '../components/SalonMap'
import {SalonPinDialog} from '../components/SalonPinDialog'
import {salonApi} from '../services/salonService'
import {money} from '../features/salonPayments/receipt'
import './SalonPage.css'
interface Sesion {usuario:string;local:string;id_usuario:number;perfil:number}
interface Mesa {mesa:string;id_usuario:number;usuario:string;desde:string}

function abrirDialogo(dialogo:HTMLDialogElement|null){
 if(!dialogo||dialogo.open)return
 if(typeof dialogo.showModal==='function')dialogo.showModal()
 else dialogo.setAttribute('open','')
}

export function SalonPage(){
 const navigate=useNavigate(),[sesion,setSesion]=useState<Sesion|null>(null),[mapa,setMapa]=useState<DistribucionSalon|null>(null)
 const [mesas,setMesas]=useState<Mesa[]>([]),[seleccion,setSeleccion]=useState<string|null>(null),[error,setError]=useState(''),[mensaje,setMensaje]=useState('')
 const [modo,setModo]=useState<'normal'|'informacion'|'mover'|'reasignar'>('normal'),[origen,setOrigen]=useState<string|null>(null)
 const [pinAccion,setPinAccion]=useState<'mover'|'reasignar'|null>(null),[autorizacion,setAutorizacion]=useState(''),[busy,setBusy]=useState(false)
 const [lista,setLista]=useState(false),[miembros,setMiembros]=useState<{id_usuario:number;nombre:string}[]>([]),[buscar,setBuscar]=useState(''),[selector,setSelector]=useState(false)
 const listaDialog=useRef<HTMLDialogElement>(null),miembrosDialog=useRef<HTMLDialogElement>(null)
 const actual=mesas.find(m=>m.mesa===seleccion)
 const [resumen,setResumen]=useState<{mesa:string;desde:string;total:number|null}|null>(null)
 const [ahora,setAhora]=useState(Date.now)
 const [origenAutorizacion,setOrigenAutorizacion]=useState<string|null>(null)
 const puedeAbrir=!!sesion&&(!actual||actual.id_usuario===sesion.id_usuario||[2,3].includes(sesion.perfil))
 const misMesas=sesion?mesas.filter(m=>m.id_usuario===sesion.id_usuario):[]
 const desde=actual?.desde
 useEffect(()=>{if(lista)abrirDialogo(listaDialog.current)},[lista])
 useEffect(()=>{if(selector)abrirDialogo(miembrosDialog.current)},[selector])
 useEffect(()=>{
  if(!sessionStorage.getItem('salon_token')){navigate('/login',{replace:true});return}
  const c=new AbortController()
  Promise.all([salonApi('me',undefined,'GET',c.signal),salonApi('distribucion',undefined,'GET',c.signal),salonApi('estado-mesas',undefined,'GET',c.signal)]).then(([s,d,m])=>{if(!c.signal.aborted){setSesion(s);setMapa(d);setMesas(m.mesas)}}).catch(e=>{if(!c.signal.aborted)setError(e.message)})
  return ()=>c.abort()
 },[navigate])
 useEffect(()=>{
  if(!seleccion||!desde||!puedeAbrir)return
  const control=new AbortController()
  salonApi<{total:number}>('mesas/'+seleccion+'/cuenta',undefined,'GET',control.signal)
   .then(data=>{if(!control.signal.aborted)setResumen({mesa:seleccion,desde,total:data.total})})
   .catch(()=>{if(!control.signal.aborted)setResumen({mesa:seleccion,desde,total:null})})
  return ()=>control.abort()
 },[seleccion,desde,puedeAbrir])
 useEffect(()=>{
  if(!desde)return
  const timer=window.setInterval(()=>setAhora(Date.now()),30000)
  return ()=>window.clearInterval(timer)
 },[desde])
 async function refrescar(){const d=await salonApi('estado-mesas');setMesas(d.mesas)}
 function terminar(){setModo('normal');setOrigen(null);setAutorizacion('');setSelector(false)}
 async function operar(destino?:string,id_usuario?:number){
  if(busy||!origen)return
  setBusy(true);setError('')
  try{await salonApi(`mesas/${origen}/${modo}`,{autorizacion,destino,id_usuario});terminar();await refrescar();setMensaje('Cambio registrado correctamente.')}
  catch(e){setError(e instanceof Error?e.message:'No se pudo completar');terminar();await refrescar().catch(()=>{})}
  finally{setBusy(false)}
 }
 async function elegir(codigo:string){
  if(busy)return
  setSeleccion(codigo);setAhora(Date.now());setError('');setMensaje('')
  const mesa=mesas.find(m=>m.mesa===codigo)
  if(modo==='informacion')return
  if(modo==='mover'){
   if(!origen){if(!mesa){setError('Selecciona una mesa con pedidos para mover.');return}setOrigen(codigo);return}
   if(mesa||codigo===origen){setError('Selecciona una mesa destino libre.');return}
   await operar(codigo);return
  }
  if(modo==='reasignar'){
   if(!mesa){setError('Selecciona una mesa atendida.');return}
   setOrigen(codigo);setBusy(true)
   try{const d=await salonApi('miembros');setMiembros(d.usuarios);setBuscar('');setSelector(true)}catch(e){setError(e instanceof Error?e.message:'No se pudo cargar')}
   finally{setBusy(false)}return
  }
 }
 const abrirPedido=(codigo:string)=>navigate('/salon/mesa/'+codigo)
 const minutos=desde?Math.max(0,Math.floor((ahora-Date.parse(desde))/60000)):null
 const total=actual&&resumen?.mesa===actual.mesa&&resumen.desde===actual.desde?resumen.total:undefined
 const elemento=mapa?.elementos.find(item=>item.codigo===seleccion)
 const etiqueta=elemento?.tipo==='puesto'?'Puesto':'Mesa'
 function pedirPin(accion:'mover'|'reasignar',mesa:string|null=null){
  setOrigenAutorizacion(mesa)
  setPinAccion(accion)
 }
 return <main className="salon-page salon-console">
  <header><h1>Salón {sesion?.local??''}</h1>
   {sesion&&<span className="salon-header-user"><CircleUserRound aria-hidden="true"/>{sesion.usuario}</span>}
  </header>
  <div className="salon-notices" aria-live="polite">
   {error&&<p role="alert">{error}</p>}{mensaje&&<p>{mensaje}</p>}
   {modo!=='normal'&&<p>{modo==='informacion'?'Selecciona una mesa para ver quién la atiende.':modo==='mover'?(origen?'Origen '+origen+'. Selecciona una mesa destino libre.':'Selecciona la mesa que deseas mover.'):'Selecciona la mesa para cambiar su miembro de equipo.'}
    <button onClick={terminar} disabled={busy}>Cancelar acción</button>
   </p>}
  </div>
  <div className="salon-console-body">
   <section className="salon-map-panel" aria-labelledby="salon-plan-title">
    <div className="salon-plan-header">
     <h2 id="salon-plan-title"><Armchair aria-hidden="true"/>Plano del salón</h2>
     <div className="salon-status-legend"><span className="salon-status">Libre</span><span className="salon-status salon-status--occupied">Ocupada</span></div>
    </div>
    <div className="salon-plan-canvas">{mapa?<SalonMap elementos={mapa.elementos} seleccion={seleccion} ocupadas={mesas.map(m=>m.mesa)} onSelect={codigo=>void elegir(codigo)}/>:!error&&<p role="status">Cargando mapa…</p>}</div>
   </section>
   <aside className="salon-console-info" aria-label="Detalle de la mesa">
    <h2>{seleccion?etiqueta+' '+seleccion:'Tu salón'}</h2>
    {seleccion&&<span className={'salon-status salon-status-badge'+(actual?' salon-status--occupied':'')}>{actual?'Ocupada':'Libre'}</span>}
    {actual?<dl className="salon-table-details">
     <div><UserRound aria-hidden="true"/><dt>Atiende</dt><dd>{actual.usuario}</dd></div>
     <div><Clock aria-hidden="true"/><dt>Tiempo abierta</dt><dd>{minutos!==null&&Number.isFinite(minutos)?minutos+' min':'—'}</dd></div>
     {puedeAbrir&&<div><ReceiptText aria-hidden="true"/><dt>Total del pedido</dt><dd>{typeof total==='number'?money(total):total===null?'No disponible':'Consultando…'}</dd></div>}
    </dl>:<p>{seleccion?'Puedes iniciar un pedido en esta mesa.':'Selecciona una mesa para ver su estado.'}</p>}
    {seleccion&&!puedeAbrir&&<p>Solo su responsable puede abrir el pedido.</p>}
    {seleccion&&modo!=='mover'&&modo!=='reasignar'&&<div className="salon-detail-actions">
     {puedeAbrir&&<button className="salon-console-primary" disabled={busy} onClick={()=>abrirPedido(seleccion)}><ReceiptText aria-hidden="true"/>{actual?'Ver pedido':'Abrir mesa'}</button>}
     {actual&&sesion?.perfil===2&&<button className="salon-console-outline" disabled={busy} onClick={()=>pedirPin('mover',seleccion)}><Move aria-hidden="true"/>Mover mesa</button>}
    </div>}
   </aside>
  </div>
  <footer className="salon-actionbar">
   {[2,3].includes(sesion?.perfil??0)&&<button onClick={()=>navigate('/salon/ventas')}><ChartNoAxesColumnIncreasing aria-hidden="true"/>Diario de ventas</button>}
   <button onClick={()=>setLista(true)}><List aria-hidden="true"/>Listar mesas</button>
   <button aria-pressed={modo==='informacion'} onClick={()=>{terminar();setModo('informacion')}}><Info aria-hidden="true"/>Información</button>
   {sesion?.perfil===2&&<><button disabled={busy} onClick={()=>pedirPin('mover')}><Move aria-hidden="true"/>Mover mesa</button><button disabled={busy} onClick={()=>pedirPin('reasignar')}><UsersRound aria-hidden="true"/>Cambiar miembro</button></>}
   <button className="salon-exit" disabled={busy} onClick={()=>{sessionStorage.removeItem('salon_token');navigate('/login',{replace:true})}}><LogOut aria-hidden="true"/>Salir</button>
  </footer>
  {pinAccion&&<SalonPinDialog accion={pinAccion} onCancel={()=>setPinAccion(null)} onAuthorized={token=>{setAutorizacion(token);setModo(pinAccion);setOrigen(origenAutorizacion);setError('');setMensaje('');setPinAccion(null)}}/>}
  {lista&&<dialog ref={listaDialog} className="salon-action-dialog salon-tables-dialog" aria-labelledby="salon-my-tables-title" onCancel={()=>setLista(false)}>
   <div className="salon-tables-dialog-heading">
    <span className="salon-dialog-icon"><Armchair aria-hidden="true"/></span>
    <div><h2 id="salon-my-tables-title">Mis mesas</h2><p>{misMesas.length===1?'1 mesa a tu cargo':misMesas.length+' mesas a tu cargo'}</p></div>
    <button className="salon-console-outline salon-dialog-dismiss" aria-label="Cerrar lista de mesas" onClick={()=>setLista(false)}><X aria-hidden="true"/></button>
   </div>
   {misMesas.length?<ul className="salon-my-tables">{misMesas.map(m=><li key={m.mesa}>
    <strong className="salon-table-code">{m.mesa}</strong>
    <div className="salon-table-owner"><span>Atiende</span><strong>{m.usuario}</strong></div>
    <span className="salon-status salon-status-badge salon-status--occupied">Ocupada</span>
    <button className="salon-console-primary" onClick={()=>abrirPedido(m.mesa)}>Ver pedido <ChevronRight aria-hidden="true"/></button>
   </li>)}</ul>:<p className="salon-my-tables-empty">No tienes mesas en atención.</p>}
   <footer><button className="salon-console-outline" onClick={()=>setLista(false)}>Cerrar</button></footer>
  </dialog>}
 {selector&&<dialog ref={miembrosDialog} className="salon-action-dialog" onCancel={e=>{if(busy)e.preventDefault();else terminar()}}><h2>Cambiar miembro ? {origen}</h2><input aria-label="Buscar miembro" placeholder="Buscar por nombre" value={buscar} onChange={e=>setBuscar(e.target.value)}/><div className="salon-linear-list">{miembros.filter(m=>m.nombre.toLocaleLowerCase().includes(buscar.toLocaleLowerCase())).map(m=><button disabled={busy} key={m.id_usuario} onClick={()=>void operar(undefined,m.id_usuario)}>{m.nombre}</button>)}</div><button disabled={busy} onClick={terminar}>Cancelar</button></dialog>}
 </main>
}
