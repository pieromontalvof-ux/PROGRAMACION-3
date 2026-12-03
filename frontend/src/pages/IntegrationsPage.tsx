import { Fragment, useEffect, useState } from 'react'
import { ChevronRight, Copy, LockKeyhole, Plug, Plus, RefreshCw, Send } from 'lucide-react'
import { Link, useParams } from 'react-router-dom'
import { useAuth } from '../context/authState'
import { API_BASE_URL } from '../config'
import './IntegrationsPage.css'

type Solicitud = {
  id: string
  id_local: number
  origen: string
  tipo: 'clientes' | 'proveedores'
  datos: Record<string, unknown>
  estado: 'PENDIENTE' | 'ERROR' | 'AGREGADO' | 'DESCARTADO' | 'ACTUALIZADO' | 'YA_REGISTRADO'
  recibido_en: string
  revisado_por: number | null
  revisado_en: string | null
  modo?: 'NUEVO' | 'ACTUALIZAR' | 'CLASIFICAR' | 'YA_REGISTRADO' | 'REVISAR'
  revision?: string
  id_registro: string | null
  mensaje: string | null
  motivo_revision?: string | null
  conflicto_nombre?: boolean
  cliente_actual?: Record<string, string | null>
  eventos: { usuario?: number; fecha: string; accion?: string; estado: Solicitud['estado']; mensaje?: string; campos?: string[] }[]
}
type Tipo = Solicitud['tipo']
type ClaveAPI = {
  id: string
  nombre: string
  id_local: number
  creado_en: string
  permiso: Tipo | 'ambos' | 'leer_clientes' | 'leer_proveedores' | 'leer_ambos'
  vence_en: string | null
  revocado_en: string | null
}
const permisosClave: Record<ClaveAPI['permiso'], string> = {
  leer_clientes: 'Leer clientes',
  leer_proveedores: 'Leer proveedores',
  leer_ambos: 'Leer clientes y proveedores',
  clientes: 'Recibir clientes',
  proveedores: 'Recibir proveedores',
  ambos: 'Recibir clientes y proveedores',
}
type Aplicacion = { insertados: number; actualizados: number; repetidos: number; omitidos: number }
type Conteo = { recibidos: number; nuevos: number; repetidos: number; invalidos: number; cambios?: number; duplicados_respuesta?: number; por_comparar?: number; aplicacion?: Aplicacion; aplicacion_error?: boolean }
type DetalleConsulta = { registros: Solicitud[]; respuesta: Record<string, unknown>; hay_mas: boolean }
const gruposHistorial = [
  { id: 'todos', etiqueta: 'Todos', estados: [] },
  { id: 'aceptados', etiqueta: 'Aceptados', estados: ['AGREGADO', 'ACTUALIZADO'] },
  { id: 'descartados', etiqueta: 'Descartados', estados: ['DESCARTADO'] },
  { id: 'registrados', etiqueta: 'Ya registrados', estados: ['YA_REGISTRADO'] },
  { id: 'pendientes', etiqueta: 'Por revisar', estados: ['PENDIENTE', 'ERROR'] },
] as const
const estadosConsulta = {
  EN_COLA: 'En cola o procesando', REINTENTO: 'Reintento programado',
  RESPONDIO: 'Respondida', FALLIDA: 'Fallida',
}
type Historial = {
  consultas: {
    id: string
    host: string
    usuario: number
    fecha: string
    codigo: number
    estado: keyof typeof estadosConsulta
    intentos: number
    reintentar_en: string | null
    mensaje: string | null
    resumen: Partial<Record<Tipo, Conteo>> | null
    errores: { tipo: Tipo; fila: number; mensaje: string }[]
    tiene_siguiente: boolean
    puede_reanudar?: boolean
    paginas_guardadas?: number
    registros: Partial<Record<Solicitud['estado'], number>>
    pendientes_por_tipo: Partial<Record<Tipo, number>>
  }[]
  hay_mas: boolean
  entradas_pendientes: Partial<Record<Tipo, number>>
  actualizacion_ms: number
}
const tipos = { clientes: 'Clientes', proveedores: 'Proveedores' } as const
type Bandeja = {
  solicitudes: Solicitud[]
  categorias: { id_categoria: number; nombre: string }[]
  hay_mas: boolean
}
const estados = {
  PENDIENTE: 'Pendiente',
  ERROR: 'Con errores',
  AGREGADO: 'Agregado',
  ACTUALIZADO: 'Actualizado',
  YA_REGISTRADO: 'Ya registrado',
  DESCARTADO: 'Descartado',
  TODOS: 'Todos',
}

const filtrosRevision = { POR_REVISAR: 'Por revisar', PENDIENTE: 'Pendientes', ERROR: 'Con errores' }
const tiposPersona = { NATURAL: 'Persona natural', JURIDICA: 'Persona jurídica', SIN_CLASIFICAR: 'Sin clasificar' }

function TablaHistorial({ registros }: { registros: Solicitud[] }) {
  const [filtro, setFiltro] = useState<(typeof gruposHistorial)[number]['id']>('todos')
  const [busqueda, setBusqueda] = useState('')
  const [traza, setTraza] = useState<string | null>(null)
  const grupos = gruposHistorial.map(grupo => ({
    ...grupo,
    filas: grupo.id === 'todos' ? registros : registros.filter(fila =>
      (grupo.estados as readonly string[]).includes(fila.estado)),
  }))
  const termino = busqueda.trim().toLocaleLowerCase('es-PE')
  const filas = (grupos.find(grupo => grupo.id === filtro)?.filas ?? []).map(fila => {
    const comercial = fila.datos.datos_comerciales as Record<string, unknown> | undefined
    return {
      fila,
      nombre: String(fila.datos.nombre ?? comercial?.razon_social ?? 'Sin nombre'),
      documento: String(fila.datos.numero_documento ?? comercial?.ruc ?? ''),
      correo: String(fila.datos.email ?? comercial?.email ?? ''),
    }
  }).filter(({ nombre, documento, correo }) =>
    [nombre, documento, correo].some(valor => valor.toLocaleLowerCase('es-PE').includes(termino)))

  return <div className="integration-history-records">
    <div className="integration-history-filters" role="group" aria-label="Estado de los registros">
      {grupos.map(grupo => <button key={grupo.id} type="button" aria-pressed={filtro === grupo.id}
        onClick={() => setFiltro(grupo.id)}>{grupo.etiqueta} <span>{grupo.filas.length}</span></button>)}
    </div>
    <label className="integration-history-search">
      <input type="search" aria-label="Buscar entre los registros de esta página"
        placeholder="Buscar por nombre, documento o correo" value={busqueda}
        onChange={evento => setBusqueda(evento.target.value)} />
    </label>
    <div className="integration-history-table" tabIndex={0} role="region" aria-label="Registros de la consulta">
      <table aria-label="Resultados de la consulta">
        <thead><tr>
          <th scope="col">Documento</th><th scope="col">Nombre</th><th scope="col">Correo</th>
          <th scope="col">Tipo</th><th scope="col">Estado</th><th scope="col">Traza</th>
        </tr></thead>
        <tbody>
          {filas.length === 0 && <tr><td colSpan={6} className="integration-history-empty">No hay registros con estos filtros.</td></tr>}
          {filas.map(({ fila, nombre, documento, correo }) => <Fragment key={fila.id}><tr>
            <td>{documento || 'Sin documento'}</td><th scope="row">{nombre}</th>
            <td>{correo || '—'}</td><td>{fila.tipo === 'clientes' ? 'Cliente' : 'Proveedor'}</td>
            <td>
              <span className="integration-request-status" data-status={fila.estado}>{estados[fila.estado]}</span>
              {fila.mensaje && <small>{fila.mensaje}</small>}
            </td>
            <td><button type="button" aria-expanded={traza === fila.id}
              onClick={() => setTraza(valor => valor === fila.id ? null : fila.id)}>
              {traza === fila.id ? 'Ocultar traza' : 'Ver traza'}
            </button></td>
          </tr>
          {traza === fila.id && <tr><td colSpan={6}><TrazaRegistro fila={fila} nombre={nombre} /></td></tr>}
          </Fragment>)}
        </tbody>
      </table>
    </div>
  </div>
}

const accionesTraza: Record<string, string> = {
  consultar: 'Recibido de la API', pendiente_validacion: 'Enviado a revisión',
  corregir: 'Corrección guardada', aplicar_lote: 'Procesado por lote',
  agregar: 'Alta en el directorio', actualizar: 'Actualización del directorio',
  descartar: 'Descartado', mismo_cliente: 'Identidad confirmada',
  personas_distintas: 'Documentos corregidos',
}
const camposTraza: Record<string, string> = {
  nombre: 'Nombre', tipo_persona: 'Tipo de persona', tipo_documento: 'Tipo de documento',
  numero_documento: 'Número de documento', email: 'Correo', telefono: 'Teléfono', direccion: 'Dirección',
}

function TrazaRegistro({ fila, nombre }: { fila: Solicitud; nombre: string }) {
  const eventos: Solicitud['eventos'] = fila.eventos.length ? fila.eventos : [{ fecha: fila.recibido_en, estado: fila.estado }]
  return <section className="integration-record-trace" aria-label={`Traza de ${nombre}`}>
    <h3>Traza de {nombre}</h3>
    <ol>{eventos.map((evento, indice) => <li key={indice}>
      <strong>{accionesTraza[evento.accion ?? ''] ?? 'Registro recibido'}</strong>
      <span>{estados[evento.estado]}</span>
      <time dateTime={evento.fecha}>{new Date(evento.fecha).toLocaleString('es-PE')}</time>
      {evento.usuario !== undefined && <span>{evento.accion === 'aplicar_lote' ? 'Solicitado por' : 'Usuario'} {evento.usuario}</span>}
      {evento.mensaje && <p>{evento.mensaje}</p>}
      {!!evento.campos?.length && <p>Campos modificados: {evento.campos.map(campo => camposTraza[campo] ?? campo).join(', ')}</p>}
    </li>)}</ol>
  </section>
}

export function IntegrationsPage() {
  const { token, localActivo } = useAuth()
  const { seccion: ruta } = useParams()
  const seccion = ruta === 'consulta' || ruta === 'bandeja' || ruta === 'historial' ? ruta : 'claves'
  const seguimiento = seccion === 'bandeja' || seccion === 'historial'
  const [actualizacion, setActualizacion] = useState(0)
  const [formularioClave, setFormularioClave] = useState(false)
  const [nombreClave, setNombreClave] = useState('')
  const [permiso, setPermiso] = useState<ClaveAPI['permiso'] | ''>('')
  const [vigencia, setVigencia] = useState('')
  const [configVigencia, setConfigVigencia] = useState<{ dias: number; maximo: number } | null>(null)
  const [consultaAbierta, setConsultaAbierta] = useState<string | null>(null)
  const [paginaDetalle, setPaginaDetalle] = useState(1)
  const [detalleHistorial, setDetalleHistorial] = useState<{ id: string; datos?: DetalleConsulta; error?: string } | null>(null)
  const [historial, setHistorial] = useState<Historial | null>(null)
  const [paginaHistorial, setPaginaHistorial] = useState(1)
  const [errorHistorial, setErrorHistorial] = useState('')
  const [filtro, setFiltro] = useState<keyof typeof filtrosRevision>('POR_REVISAR')
  const [consultaRevision, setConsultaRevision] = useState<string | null>(null)
  const [persona, setPersona] = useState('')
  const [tipo, setTipo] = useState<Tipo>('clientes')
  const [url, setUrl] = useState('')
  const [claveExterna, setClaveExterna] = useState('')
  const [tipoConsulta, setTipoConsulta] = useState<Tipo | ''>('')
  const [detalleAbierto, setDetalleAbierto] = useState<string | null>(null)
  const [correccionSinGuardar, setCorreccionSinGuardar] = useState<string | null>(null)
  const [seleccion, setSeleccion] = useState<string[]>([])
  const [mostrarClave, setMostrarClave] = useState(false)
  const [identificadorVisible, setIdentificadorVisible] = useState<string | null>(null)
  const [claveGenerada, setClaveGenerada] = useState<(ClaveAPI & { clave: string }) | null>(null)
  const [claves, setClaves] = useState<ClaveAPI[]>([])
  const [horaClaves, setHoraClaves] = useState(Date.now)
  const [revisionClaves, setRevisionClaves] = useState(0)
  const [errorClaves, setErrorClaves] = useState('')
  const [pagina, setPagina] = useState(1)
  const [version, setVersion] = useState(0)
  const [bandeja, setBandeja] = useState<Bandeja | null>(null)
  const [categorias, setCategorias] = useState<Record<string, number[]>>({})
  const [ocupado, setOcupado] = useState<string | null>(null)
  const [aviso, setAviso] = useState('')
  const [error, setError] = useState('')
  const [seccionAnterior, setSeccionAnterior] = useState(seccion)
  if (seccion !== seccionAnterior) {
    setSeccionAnterior(seccion)
    setPagina(1)
    setConsultaRevision(null)
    setPaginaHistorial(1)
    setBandeja(null)
    setHistorial(null)
    setSeleccion([])
    setError('')
    setAviso('')
  }
  const clavePropia = claveGenerada?.id_local === localActivo?.id_local ? claveGenerada?.clave : undefined
  const base = API_BASE_URL.replace(/\/$/, '') + '/v1/integraciones'
  const urlSalida = new URL(`${base}/salida`, window.location.origin)
  const urlsLectura: Partial<Record<ClaveAPI['permiso'], string>> = {
    leer_clientes: new URL('?tipo=clientes', urlSalida).href,
    leer_proveedores: new URL('?tipo=proveedores', urlSalida).href,
    leer_ambos: urlSalida.href,
  }

  const intervaloMs = historial?.actualizacion_ms
  useEffect(() => {
    if (!seguimiento || !intervaloMs) return
    const timer = window.setInterval(() => setActualizacion(valor => valor + 1), intervaloMs)
    return () => window.clearInterval(timer)
  }, [seguimiento, intervaloMs])

  useEffect(() => {
    if (!token || seccion !== 'bandeja' || !consultaRevision) return
    const control = new AbortController()
    const parametros = new URLSearchParams({ estado: filtro, pagina: String(pagina), tipo })
    parametros.set('consulta', consultaRevision)
    if (tipo === 'clientes' && persona) parametros.set('persona', persona)
    fetch(`${base}/bandeja?${parametros}`, {
      headers: { Authorization: `Bearer ${token}` }, signal: control.signal,
    }).then(async respuesta => {
      const datos = await respuesta.json()
      if (!respuesta.ok) throw new Error(datos.mensaje || 'No se pudo cargar la bandeja.')
      if (!control.signal.aborted) setBandeja(datos)
    }).catch(fallo => {
      if (!control.signal.aborted) setError(String(fallo.message))
    })
    return () => control.abort()
  }, [base, token, filtro, pagina, tipo, version, seccion, actualizacion, consultaRevision, persona])

  useEffect(() => {
    if (!token || seccion !== 'claves') return
    const control = new AbortController()
    fetch(`${base}/mi-api/clave`, {
      headers: { Authorization: `Bearer ${token}` }, signal: control.signal, cache: 'no-store',
    }).then(async respuesta => {
      const datos = await respuesta.json()
      if (!respuesta.ok) throw new Error(datos.mensaje ?? 'No se pudieron cargar las claves.')
      if (!control.signal.aborted) {
        setClaves(datos.claves)
        setHoraClaves(Date.now())
        setConfigVigencia({ dias: datos.vigencia_dias, maximo: datos.vigencia_max_dias })
        setErrorClaves('')
      }
    }).catch(fallo => {
      if (!control.signal.aborted) setErrorClaves(String(fallo.message))
    })
    return () => control.abort()
  }, [base, revisionClaves, seccion, token])

  useEffect(() => {
    if (!token || !seguimiento) return
    const control = new AbortController()
    fetch(`${base}/historial/consultas?pagina=${paginaHistorial}&por_revisar=${seccion === 'bandeja' ? 1 : 0}`, {
      headers: { Authorization: `Bearer ${token}` }, signal: control.signal,
    }).then(async respuesta => {
      const datos = await respuesta.json()
      if (!respuesta.ok) throw new Error(datos.mensaje ?? 'No se pudo cargar el historial.')
      if (!control.signal.aborted) {
        setHistorial(datos)
        setErrorHistorial('')
      }
    }).catch(fallo => {
      if (!control.signal.aborted) setErrorHistorial(String(fallo.message))
    })
    return () => control.abort()
  }, [base, paginaHistorial, seccion, seguimiento, token, version, actualizacion])

  useEffect(() => {
    if (!token || seccion !== 'historial' || !consultaAbierta) return
    const control = new AbortController()
    fetch(`${base}/historial/consultas/${consultaAbierta}?pagina=${paginaDetalle}`, {
      headers: { Authorization: `Bearer ${token}` }, signal: control.signal, cache: 'no-store',
    }).then(async respuesta => {
      const datos = await respuesta.json()
      if (!respuesta.ok) throw new Error(datos.mensaje ?? 'No se pudo abrir la consulta.')
      if (!control.signal.aborted) setDetalleHistorial({ id: consultaAbierta, datos })
    }).catch(fallo => {
      if (!control.signal.aborted) setDetalleHistorial({ id: consultaAbierta, error: String(fallo.message) })
    })
    return () => control.abort()
  }, [base, consultaAbierta, paginaDetalle, seccion, token, version])

  async function copiar(valor: string) {
    try {
      await navigator.clipboard.writeText(valor)
      setAviso('Copiado al portapapeles.')
    } catch {
      setError('No se pudo copiar. Selecciona y copia el texto visible.')
    }
  }

  async function generarClave() {
    setErrorClaves('')
    setOcupado('clave')
    try {
      const respuesta = await fetch(`${base}/mi-api/clave`, {
        method: 'POST', cache: 'no-store',
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ nombre: nombreClave.trim(), permiso, vigencia_dias: vigencia ? Number(vigencia) : null }),
      })
      const datos = await respuesta.json()
      if (!respuesta.ok) throw new Error(datos.mensaje ?? 'No se pudo generar la clave.')
      setMostrarClave(false)
      setClaveGenerada(datos)
      setFormularioClave(false)
      setNombreClave('')
      setPermiso('')
      setRevisionClaves(vez => vez + 1)
    } catch (fallo) {
      setErrorClaves(String((fallo as Error).message))
    } finally {
      setOcupado(null)
    }
  }

  async function revocarClave(clave: ClaveAPI) {
    if (!window.confirm(`¿Revocar la clave de ${clave.nombre}? Ese programa ya no podrá usarla.`)) return
    setErrorClaves('')
    setOcupado('clave')
    try {
      const respuesta = await fetch(`${base}/mi-api/clave/${clave.id}`, {
        method: 'DELETE', headers: { Authorization: `Bearer ${token}` },
      })
      const datos = await respuesta.json()
      if (!respuesta.ok) throw new Error(datos.mensaje ?? 'No se pudo revocar la clave.')
      if (claveGenerada?.id === clave.id) setClaveGenerada(null)
      setRevisionClaves(vez => vez + 1)
    } catch (fallo) {
      setErrorClaves(String((fallo as Error).message))
    } finally {
      setOcupado(null)
    }
  }

  async function solicitar(anterior?: string) {
    setOcupado('consulta')
    setError('')
    setAviso('')
    try {
      const respuesta = await fetch(`${base}/consultar`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify(anterior ? { anterior, todas_paginas: true }
          : { url: url.trim(), clave: claveExterna.trim(), tipo: tipoConsulta || undefined, todas_paginas: true }),
      })
      const datos = await respuesta.json()
      if (!respuesta.ok) throw new Error(datos.mensaje ?? 'No se pudo consultar la API externa.')
      if (!anterior) setClaveExterna('')
      setAviso('Solicitud puesta en cola. Puedes seguir trabajando y revisar su estado en la bandeja.')
      setVersion(value => value + 1)
    } catch (fallo) {
      setError(String((fallo as Error).message))
    } finally {
      setOcupado(null)
    }
  }

  async function aplicarLote(consulta: string) {
    setOcupado('revision')
    setError('')
    setAviso('')
    try {
      const respuesta = await fetch(`${base}/bandeja/lotes/${consulta}`, {
        method: 'POST', headers: { Authorization: `Bearer ${token}` },
      })
      const resultado = await respuesta.json()
      if (!respuesta.ok) throw new Error(resultado.mensaje ?? 'No se pudo aplicar el lote.')
      setAviso(`${resultado.insertados} agregados, ${resultado.actualizados} actualizados, ${resultado.repetidos} repetidos y ${resultado.omitidos} pendientes de revisión.`)
      setSeleccion([])
      setVersion(value => value + 1)
    } catch (fallo) {
      setError(String((fallo as Error).message))
    } finally {
      setOcupado(null)
    }
  }

  async function reanudarConsulta(consulta: string, clave: string) {
    setOcupado('consulta')
    setError('')
    setAviso('')
    try {
      const respuesta = await fetch(`${base}/consultar/${consulta}/reanudar`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ clave }),
      })
      const datos = await respuesta.json()
      if (!respuesta.ok) throw new Error(datos.mensaje ?? 'No se pudo reanudar la consulta.')
      setAviso('Consulta reanudada desde la última página guardada.')
      setVersion(valor => valor + 1)
    } catch (fallo) {
      setError(String((fallo as Error).message))
    } finally {
      setOcupado(null)
    }
  }

  async function guardarCorreccion(item: Solicitud, formulario: HTMLFormElement) {
    setOcupado('revision')
    setError('')
    setAviso('')
    const datos = Object.fromEntries(new FormData(formulario))
    try {
      const respuesta = await fetch(`${base}/bandeja/${item.id}`, {
        method: 'PATCH',
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify(datos),
      })
      const resultado = await respuesta.json()
      if (!respuesta.ok) throw new Error(resultado.mensaje ?? 'No se pudo guardar la corrección.')
      setBandeja(valor => valor && {
        ...valor, solicitudes: valor.solicitudes.map(fila => fila.id === item.id ? resultado : fila),
      })
      setCorreccionSinGuardar(null)
      setAviso(resultado.motivo_revision
        ? `Corrección guardada. Sigue pendiente: ${resultado.motivo_revision}`
        : 'Corrección guardada. El cliente sigue en la bandeja y puede aplicarse al catálogo.')
      setVersion(valor => valor + 1)
    } catch (fallo) {
      setError(String((fallo as Error).message))
    } finally {
      setOcupado(null)
    }
  }

  async function resolverConflicto(item: Solicitud, documentoExistente?: string) {
    const mensaje = documentoExistente
      ? '¿Confirmas que son personas distintas y que este es el documento correcto de la ficha existente?'
      : '¿Confirmas que ambas fichas corresponden a la misma persona y que los datos propuestos son correctos?'
    if (!window.confirm(mensaje)) return
    setOcupado('revision')
    setError('')
    setAviso('')
    try {
      const respuesta = await fetch(`${base}/bandeja/${item.id}/resolver-conflicto`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          decision: documentoExistente ? 'personas_distintas' : 'mismo_cliente',
          documento_existente: documentoExistente, revision: item.revision,
        }),
      })
      const resultado = await respuesta.json()
      if (!respuesta.ok) throw new Error(resultado.mensaje ?? 'No se pudo resolver el conflicto.')
      setAviso(resultado.mensaje)
      setDetalleAbierto(null)
      setSeleccion([])
      setVersion(valor => valor + 1)
    } catch (fallo) {
      setError(String((fallo as Error).message))
      setVersion(valor => valor + 1)
    } finally {
      setOcupado(null)
    }
  }

  async function enviarDecision(item: Solicitud, accion: 'agregar' | 'actualizar' | 'descartar', tipoPersona?: string) {
    const respuesta = await fetch(`${base}/bandeja/${item.id}`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ accion, tipo_persona: tipoPersona, revision: item.revision, ids_categorias: categorias[item.id] }),
    })
    const resultado = await respuesta.json()
    if (!respuesta.ok || resultado.estado === 'ERROR') {
      throw new Error(resultado.mensaje ?? 'No se pudo revisar la solicitud.')
    }
    return resultado.estado as Solicitud['estado']
  }

  async function revisar(items: Solicitud[], accion: 'agregar' | 'actualizar' | 'descartar', tipoPersona?: string) {
    setOcupado('revision')
    setError('')
    setAviso('')
    const fallos: string[] = []
    let completados = 0
    let repetidos = 0
    try {
      for (const item of items) {
        try {
          const estado = await enviarDecision(item, accion, tipoPersona)
          if (estado === 'YA_REGISTRADO') repetidos += 1
          else completados += 1
        } catch (fallo) {
          const nombre = typeof item.datos.nombre === 'string' ? item.datos.nombre : item.id
          fallos.push(`${nombre}: ${(fallo as Error).message}`)
        }
      }
      const resumen = []
      const resultado = { agregar: 'agregados al catálogo', actualizar: 'actualizados', descartar: 'descartados' }
      if (completados) resumen.push(`${completados} ${resultado[accion]}.`)
      if (repetidos) resumen.push(`${repetidos} ya estaban registrados.`)
      if (resumen.length) setAviso(resumen.join(' '))
      if (fallos.length) setError(fallos.join('\n'))
      setSeleccion([])
      setVersion(value => value + 1)
    } finally {
      setOcupado(null)
    }
  }

  function cambiarPagina(nueva: number) {
    setError('')
    setBandeja(null)
    setSeleccion([])
    setDetalleAbierto(null)
    setPagina(nueva)
  }

  const seleccionables = (bandeja?.solicitudes ?? []).filter(item =>
    (item.estado === 'PENDIENTE' || item.estado === 'ERROR') && item.modo !== 'YA_REGISTRADO')
  const seleccionados = seleccionables.filter(item => seleccion.includes(item.id))
  const altasSeleccionadas = seleccionados.filter(item =>
    item.id !== correccionSinGuardar && (!item.modo || item.modo === 'NUEVO'))
  const todaLaPagina = seleccionables.length > 0 && seleccionados.length === seleccionables.length
  const faltanCategorias = altasSeleccionadas.some(item => item.tipo === 'proveedores' && !categorias[item.id]?.length)

  function alternarRevision(id: string, disponibles: Partial<Record<Tipo, number>>) {
    cambiarPagina(1)
    setFiltro('POR_REVISAR')
    setPersona('')
    if (consultaRevision === id) {
      setConsultaRevision(null)
    } else {
      setConsultaRevision(id)
      setTipo(disponibles.clientes ? 'clientes' : 'proveedores')
    }
  }

  const tablaRevision = consultaRevision && <section id={`revision-${consultaRevision}`}
    className="integration-review-panel" aria-label="Registros por revisar">
    <div className="integration-toolbar">
      <div className="integration-tabs" aria-label="Tipo de registro">
        {(Object.keys(tipos) as Tipo[]).map(nombre => <button type="button" key={nombre} aria-pressed={tipo === nombre}
          onClick={() => { if (tipo !== nombre) { cambiarPagina(1); setTipo(nombre) } }}>{tipos[nombre]}</button>)}
      </div>
      <label>Estado <select value={filtro} onChange={e => {
        cambiarPagina(1)
        setFiltro(e.target.value as keyof typeof filtrosRevision)
      }}>{Object.entries(filtrosRevision).map(([id, nombre]) => <option key={id} value={id}>{nombre}</option>)}</select></label>
      {tipo === 'clientes' && <label>Tipo de persona <select value={persona} onChange={e => {
        cambiarPagina(1)
        setPersona(e.target.value)
      }}><option value="">Todos</option>
        {Object.entries(tiposPersona).map(([id, nombre]) => <option key={id} value={id}>{nombre}</option>)}
      </select></label>}
      <div className="integration-actions">
        <button className="integration-primary" type="button" disabled={ocupado !== null || !altasSeleccionadas.length || faltanCategorias}
          onClick={() => void revisar(altasSeleccionadas, 'agregar')}>Agregar nuevos ({altasSeleccionadas.length})</button>
        <button type="button" disabled={ocupado !== null || !seleccionados.length}
          onClick={() => {
            if (window.confirm(`¿Descartar ${seleccionados.length} registros seleccionados?`)) void revisar(seleccionados, 'descartar')
          }}>Descartar seleccionados</button>
      </div>
    </div>
    {faltanCategorias && <p>Elige categorías para cada proveedor seleccionado.</p>}
    {!bandeja && !error && <p role="status">Cargando solicitudes...</p>}
    {bandeja?.solicitudes.length === 0 && <p>No hay solicitudes con este estado.</p>}
    {bandeja && bandeja.solicitudes.length > 0 && <div className="integration-request-scroll" tabIndex={0}
      role="region" aria-label="Tabla de solicitudes">
      <table className="integration-requests" aria-label="Solicitudes de integración">
        <thead><tr>
          <th scope="col" className="integration-request-check">
            <input type="checkbox" aria-label="Seleccionar todos los registros de esta página"
              title="Seleccionar toda esta página" checked={todaLaPagina} disabled={ocupado !== null || !seleccionables.length}
              ref={entrada => { if (entrada) entrada.indeterminate = !todaLaPagina && seleccionados.length > 0 }}
              onChange={e => setSeleccion(e.target.checked ? seleccionables.map(item => item.id) : [])} />
          </th>
          <th scope="col">{tipos[tipo]}</th>{tipo === 'clientes' && <th scope="col">Tipo de persona</th>}<th scope="col">Documento</th><th scope="col">Origen</th>
          <th scope="col">Recepción</th><th scope="col">Estado</th><th scope="col">Acciones</th>
        </tr></thead>
        <tbody>{bandeja.solicitudes.map(item => {
          const comercial = item.datos.datos_comerciales as Record<string, unknown> | undefined
          const documento = item.datos.numero_documento ?? comercial?.ruc
          const nombre = typeof item.datos.nombre === 'string' && item.datos.nombre.trim() ? item.datos.nombre : 'Sin nombre'
          const editable = (item.estado === 'PENDIENTE' || item.estado === 'ERROR') && item.modo !== 'YA_REGISTRADO'
          const alta = !item.modo || item.modo === 'NUEVO'
          const etiqueta = item.modo === 'YA_REGISTRADO' ? 'Ya registrado'
            : item.modo === 'ACTUALIZAR' ? 'Cambios por revisar'
              : item.modo === 'CLASIFICAR' ? 'Sin clasificar'
                : item.modo === 'REVISAR' ? 'Requiere corrección' : estados[item.estado]
          const requiereCategoria = item.tipo === 'proveedores' && !categorias[item.id]?.length
          const abierto = detalleAbierto === item.id
          const sinGuardar = abierto && correccionSinGuardar === item.id
          const actualizar = item.modo === 'ACTUALIZAR' || item.conflicto_nombre
          const recibido = new Date(item.recibido_en)
          return <Fragment key={item.id}>
            <tr data-selected={seleccion.includes(item.id)}>
              <td className="integration-request-check">{editable && <input type="checkbox"
                aria-label={`Seleccionar a ${nombre}`} checked={seleccion.includes(item.id)} disabled={ocupado !== null}
                onChange={e => {
                  const marcado = e.target.checked
                  setSeleccion(ids => marcado ? [...ids, item.id] : ids.filter(id => id !== item.id))
                }} />}</td>
              <th scope="row">{nombre}</th>
              {tipo === 'clientes' && <td>{item.datos.tipo_persona === 'NATURAL' || item.datos.tipo_persona === 'JURIDICA'
                ? tiposPersona[item.datos.tipo_persona] : tiposPersona.SIN_CLASIFICAR}</td>}
              <td className="integration-request-nowrap">{documento ? String(documento) : <span className="integration-request-muted">Sin documento</span>}</td>
              <td className="integration-request-source">{item.origen}</td>
              <td className="integration-request-nowrap"><time dateTime={item.recibido_en}>
                {recibido.toLocaleDateString('es-PE')}<small>{recibido.toLocaleTimeString('es-PE', { hour: '2-digit', minute: '2-digit' })}</small>
              </time></td>
              <td><span className="integration-request-status" data-status={item.estado}>{etiqueta}</span></td>
              <td><div className="integration-request-actions">
                <button type="button" aria-expanded={abierto} aria-controls={abierto ? `solicitud-${item.id}` : undefined}
                  aria-label={`${abierto ? 'Cerrar detalle' : 'Ver detalle'} de ${nombre}`}
                  onClick={() => {
                    setCorreccionSinGuardar(null)
                    setDetalleAbierto(abierto ? null : item.id)
                  }}>{abierto ? 'Cerrar' : requiereCategoria && editable ? 'Revisar' : 'Detalle'}</button>
                {editable && <>
                  {alta && <button className="integration-primary" type="button" disabled={ocupado !== null || requiereCategoria || sinGuardar}
                    onClick={() => void revisar([item], 'agregar')} aria-label={`Agregar a ${nombre}`}>Agregar</button>}
                  {item.modo === 'ACTUALIZAR' && !abierto && <button className="integration-primary" type="button"
                    onClick={() => {
                      setCorreccionSinGuardar(null)
                      setDetalleAbierto(item.id)
                    }}>Revisar cambios</button>}
                  <button type="button" disabled={ocupado !== null} onClick={() => void revisar([item], 'descartar')}
                    aria-label={`Descartar a ${nombre}`}>Descartar</button>
                </>}
              </div></td>
            </tr>
            {abierto && <tr className="integration-request-detail"><td colSpan={tipo === 'clientes' ? 8 : 7}>
              <div id={`solicitud-${item.id}`} className="integration-request-detail-body">
                <h3>Detalle de {nombre}</h3>
                {item.motivo_revision ? <p><strong>Motivo de revisión</strong> · {item.motivo_revision}</p>
                  : item.mensaje && <p>{item.mensaje}</p>}
                {item.cliente_actual && <dl className="integration-current-client" aria-label="Datos actuales del directorio">
                  {Object.entries({ nombre: 'Nombre registrado', numero_documento: 'Documento', tipo_persona: 'Tipo de persona',
                    email: 'Correo', telefono: 'Teléfono', direccion: 'Dirección' }).map(([campo, etiqueta]) => {
                    const valor = item.cliente_actual?.[campo]
                    return <div key={campo}>
                      <dt>{etiqueta}</dt>
                      <dd>{campo === 'numero_documento' && valor ? `${item.cliente_actual?.tipo_documento ?? ''} ${valor}`
                        : campo === 'tipo_persona' && (valor === 'NATURAL' || valor === 'JURIDICA')
                          ? tiposPersona[valor] : valor || '—'}</dd>
                    </div>
                  })}
                </dl>}
                {editable && item.tipo === 'clientes' && <form className="integration-correction"
                  onChange={() => setCorreccionSinGuardar(item.id)} onSubmit={evento => {
                  evento.preventDefault()
                  if (sinGuardar) void guardarCorreccion(item, evento.currentTarget)
                }}>
                  <fieldset><legend>Corregir datos del cliente</legend>
                    <div className="integration-correction-fields">
                      <label>Nombre o razón social (obligatorio) <input name="nombre" required maxLength={200} defaultValue={String(item.datos.nombre ?? '')} /></label>
                      <label>Tipo de documento (obligatorio) <select name="tipo_documento" required defaultValue={String(item.datos.tipo_documento ?? '')}>
                        <option value="">Selecciona un documento</option>
                        {['DNI', 'RUC', 'CE', 'PASAPORTE'].map(valor => <option key={valor}>{valor}</option>)}
                      </select></label>
                      <label>Número de documento (obligatorio) <input name="numero_documento" required maxLength={30} defaultValue={String(item.datos.numero_documento ?? '')} /></label>
                      <label className="integration-person-field">Tipo de persona <select name="tipo_persona"
                        aria-describedby={`persona-ayuda-${item.id}`} defaultValue={String(item.datos.tipo_persona ?? '')}>
                        <option value="">Automático</option>
                        <option value="NATURAL">{tiposPersona.NATURAL}</option>
                        <option value="JURIDICA">{tiposPersona.JURIDICA}</option>
                      </select>
                        <small id={`persona-ayuda-${item.id}`}>DNI, CE y pasaporte se clasifican como persona natural. En RUC, 10 o 15 indica persona natural y 20, persona jurídica. Si el tipo no se puede deducir, selecciónalo manualmente.</small>
                      </label>
                    </div>
                    <div className="integration-correction-fields">
                      <label>Correo (opcional) <input name="email" type="email" maxLength={200} defaultValue={String(item.datos.email ?? '')} /></label>
                      <label>Teléfono (opcional) <input name="telefono" type="tel" maxLength={40} defaultValue={String(item.datos.telefono ?? '')} /></label>
                      <label>Dirección (opcional) <input name="direccion" maxLength={300} defaultValue={String(item.datos.direccion ?? '')} /></label>
                    </div>
                    {sinGuardar && <button className="integration-primary" type="submit" disabled={ocupado !== null}>Guardar corrección</button>}
                    {!sinGuardar && actualizar && <button className="integration-primary" type="button" disabled={ocupado !== null}
                      onClick={() => item.conflicto_nombre ? void resolverConflicto(item) : void revisar([item], 'actualizar')}>Actualizar datos</button>}
                  </fieldset>
                </form>}
                {item.modo === 'CLASIFICAR' && <form className="integration-actions" onSubmit={evento => {
                  evento.preventDefault()
                  const personaElegida = new FormData(evento.currentTarget).get('tipo_persona')
                  if (typeof personaElegida === 'string' && personaElegida) void revisar([item], 'agregar', personaElegida)
                }}>
                  <label>Tipo de persona <select name="tipo_persona" defaultValue="" required>
                    <option value="">Selecciona un tipo</option>
                    <option value="NATURAL">{tiposPersona.NATURAL}</option>
                    <option value="JURIDICA">{tiposPersona.JURIDICA}</option>
                  </select></label>
                  <button className="integration-primary" type="submit" disabled={ocupado !== null}>Agregar cliente</button>
                </form>}
                {item.conflicto_nombre && !sinGuardar && <details>
                  <summary>Son personas distintas</summary>
                  <form className="integration-correction" onSubmit={evento => {
                    evento.preventDefault()
                    const documento = String(new FormData(evento.currentTarget).get('documento_existente') ?? '').trim()
                    if (documento) void resolverConflicto(item, documento)
                  }}>
                    <fieldset><legend>Corregir el documento de la ficha registrada</legend>
                      <div className="integration-correction-fields">
                        <label>Número correcto del {String(item.datos.tipo_documento)} de la ficha existente
                          <input name="documento_existente" required maxLength={30} />
                        </label>
                      </div>
                      <button type="submit" disabled={ocupado !== null}>Corregir ficha existente e incorporar cliente</button>
                    </fieldset>
                  </form>
                </details>}
                {item.id_registro && <p>Registro incorporado <code>{item.id_registro}</code></p>}
                {item.revisado_en && <p>Revisado por usuario {item.revisado_por} el {new Date(item.revisado_en).toLocaleString('es-PE')}</p>}
                {editable && item.tipo === 'proveedores' && <fieldset><legend>Categorías para agregar al proveedor</legend>
                  {bandeja.categorias.length === 0 && <p>Primero crea una categoría activa en Productos.</p>}
                  {bandeja.categorias.map(c => <label key={c.id_categoria}>
                    <input type="checkbox" checked={categorias[item.id]?.includes(c.id_categoria) ?? false}
                      onChange={e => {
                        const checked = e.target.checked
                        setCategorias(valor => ({ ...valor, [item.id]: checked
                          ? [...(valor[item.id] ?? []), c.id_categoria]
                          : (valor[item.id] ?? []).filter(id => id !== c.id_categoria) }))
                      }} />{c.nombre}
                  </label>)}
                </fieldset>}
                {(!editable || item.tipo !== 'clientes') && <dl>{Object.entries({ ...item.datos, ...comercial }).filter(([campo, valor]) =>
                  campo !== 'datos_comerciales' && typeof valor === 'string' && valor.trim()
                ).map(([campo, valor]) => <div key={campo}>
                  <dt>{campo.replaceAll('_', ' ')}</dt><dd>{String(valor)}</dd>
                </div>)}</dl>}
              </div>
            </td></tr>}
          </Fragment>
        })}</tbody>
      </table>
    </div>}
    {bandeja && (pagina > 1 || bandeja.hay_mas) && <nav aria-label="Páginas de solicitudes">
      <button type="button" disabled={pagina === 1} onClick={() => cambiarPagina(pagina - 1)}>Anterior</button>
      <span>Página {pagina}</span>
      <button type="button" disabled={!bandeja.hay_mas} onClick={() => cambiarPagina(pagina + 1)}>Siguiente</button>
    </nav>}
  </section>

  return <section className="integration-inbox">
    <header className="integration-banner">
      <div className="integration-banner-title"><span className="integration-banner-icon"><Plug aria-hidden="true" /></span>
        <div><h1>Integraciones API</h1><p>{seccion === 'consulta'
          ? 'Consulta datos de clientes y proveedores de otro sistema.'
          : seccion === 'historial' ? 'Consulta los resultados de las solicitudes externas.'
          : seccion === 'bandeja' ? 'Revisa los clientes y proveedores recibidos antes de agregarlos.'
          : 'Gestiona las claves de acceso y consulta el historial de integraciones.'}</p></div>
      </div>
      <button type="button" onClick={() => { setError(''); setVersion(value => value + 1); setRevisionClaves(value => value + 1) }}>
        <RefreshCw size={19} aria-hidden="true" />Actualizar
      </button>
    </header>
    <div className="integration-panels" hidden={seccion !== 'consulta'}>
      <form className="integration-help integration-query-form" hidden={seccion !== 'consulta'} autoComplete="off" onSubmit={e => { e.preventDefault(); void solicitar() }}>
        <h2>Consultar otra API</h2>
        <div className="integration-query-fields">
        <label>URL del otro programa<input type="text" inputMode="url" autoComplete="off" required value={url}
          onChange={e => { setUrl(e.target.value); setClaveExterna('') }} placeholder="https://sistema.example/api/directorio" /></label>
        <label>Clave de la API externa (opcional)
          <span className="integration-query-secret">
            <LockKeyhole size={18} aria-hidden="true" />
            <input type="password" autoComplete="new-password" value={claveExterna} maxLength={2048}
              onChange={e => setClaveExterna(e.target.value)} />
          </span>
          <small>Pega la clave sin el prefijo Bearer.</small>
        </label>
        </div>
        <details className="integration-query-options" open><summary><ChevronRight size={18} aria-hidden="true" />Opciones de la consulta</summary>
          <label>Si la API devuelve una lista sin identificar <select value={tipoConsulta} onChange={e => setTipoConsulta(e.target.value as Tipo | '')}>
            <option value="">Detectar automáticamente</option><option value="clientes">La lista contiene clientes</option><option value="proveedores">La lista contiene proveedores</option>
          </select></label>
        </details>
        <details className="integration-query-format">
          <summary><ChevronRight size={18} aria-hidden="true" />Formato común para otras APIs</summary>
          <p>Devuelve una lista bajo <code>clientes</code> o <code>proveedores</code>. Para aplicar clientes al directorio, envía nombre, tipo y número de documento. Correo, teléfono y dirección son opcionales.</p>
          <pre>{JSON.stringify({ clientes: [{ nombre: 'Cliente de prueba', tipo_documento: 'DNI', numero_documento: '01234567' }] }, null, 2)}</pre>
          <p>Si quedan páginas, devuelve <code>paginacion.hayMas</code> y <code>paginacion.siguienteCursor</code>. Barbarito enviará ese valor en el parámetro <code>cursor</code>.</p>
        </details>
        <div className="integration-query-actions"><button className="integration-primary" type="submit" disabled={ocupado !== null}>
          <Send size={16} aria-hidden="true" />{ocupado === 'consulta' ? 'Solicitando...' : 'Solicitar datos'}
        </button></div>
      </form>
    </div>
    <section className="integration-help integration-keys integration-keys-panel" hidden={seccion !== 'claves'} aria-labelledby="claves-local">
      <div className="integration-toolbar">
        <h2 id="claves-local">Claves de Barbarito</h2>
        <button className="integration-primary" type="button" disabled={ocupado !== null || !localActivo || !configVigencia}
          onClick={() => {
            if (!configVigencia) return
            setVigencia(String(configVigencia.dias))
            setErrorClaves('')
            setFormularioClave(true)
          }} aria-expanded={formularioClave}><Plus size={18} aria-hidden="true" />Generar nueva clave</button>
      </div>
      {formularioClave && <form className="integration-help integration-create-key" onSubmit={evento => {
        evento.preventDefault()
        if (nombreClave.trim() && permiso && ocupado === null) void generarClave()
      }}>
        <h2>Nueva clave de Barbarito</h2>
        <label>Nombre<input value={nombreClave} onChange={evento => setNombreClave(evento.target.value)} maxLength={80} required /></label>
        <label>Permiso<select required value={permiso} onChange={evento => setPermiso(evento.target.value as ClaveAPI['permiso'] | '')}>
          <option value="">Selecciona un permiso</option>
          <option value="leer_clientes">{permisosClave.leer_clientes}</option>
          <option value="leer_proveedores">{permisosClave.leer_proveedores}</option>
          <option value="leer_ambos">{permisosClave.leer_ambos}</option>
        </select></label>
        <label>Caducidad en días
          <input type="number" min={1} max={configVigencia?.maximo} step={1} value={vigencia}
            onChange={evento => setVigencia(evento.target.value)} />
          <small>Deja el campo vacío para crear una clave sin caducidad.</small>
        </label>
        <div className="integration-actions">
          <button type="button" disabled={ocupado !== null} onClick={() => { setFormularioClave(false); setErrorClaves('') }}>Cancelar</button>
          <button className="integration-primary" type="submit" disabled={ocupado !== null || !nombreClave.trim() || !permiso}>Crear clave</button>
        </div>
      </form>}
        {clavePropia && <div className="integration-copy">
          <label>Nueva clave de Barbarito<input type={mostrarClave ? 'text' : 'password'}
            readOnly value={clavePropia} autoComplete="off" /></label>
          <button type="button" onClick={() => setMostrarClave(valor => !valor)}>{mostrarClave ? 'Ocultar' : 'Mostrar'}</button>
          <button type="button" onClick={() => void copiar(clavePropia)}>Copiar clave</button>
        </div>}
      {errorClaves && <p role="alert">{errorClaves}</p>}
      {claves.length > 0 && <div className="integration-table-scroll" tabIndex={0} role="region" aria-labelledby="claves-local">
        <table aria-labelledby="claves-local">
          <thead><tr>
            <th scope="col">Nombre</th><th scope="col">Estado</th>
            <th scope="col">Identificador</th><th scope="col">Permiso</th><th scope="col">Caducidad</th><th scope="col">Creada</th><th scope="col">Acciones</th>
          </tr></thead>
          <tbody>{claves.map(clave => <tr key={clave.id}>
            <th scope="row">{clave.nombre}</th>
            <td><span className="integration-key-status" data-revoked={Boolean(clave.revocado_en)}>
              {clave.revocado_en ? 'Revocada' : clave.vence_en && Date.parse(clave.vence_en) <= horaClaves ? 'Vencida' : 'Activa'}
            </span></td>
            <td>
              <div className="integration-identifier">
                <code>{identificadorVisible === clave.id ? clave.id : `${clave.id.slice(0, 8)}...`}</code>
                <button type="button" aria-expanded={identificadorVisible === clave.id}
                  aria-label={`${identificadorVisible === clave.id ? 'Ocultar' : 'Mostrar'} identificador de ${clave.nombre}`}
                  onClick={() => setIdentificadorVisible(visible => visible === clave.id ? null : clave.id)}>
                  {identificadorVisible === clave.id ? 'Ocultar' : 'Mostrar'}
                </button>
              </div>
            </td>
            <td>{permisosClave[clave.permiso]}</td>
            <td>{clave.vence_en ? new Date(clave.vence_en).toLocaleString('es-PE') : 'Sin caducidad'}</td>
            <td>{new Date(clave.creado_en).toLocaleDateString('es-PE')}</td>
            <td><div className="integration-request-actions">
              {urlsLectura[clave.permiso] && <button type="button"
                onClick={() => void copiar(urlsLectura[clave.permiso] ?? '')}
                aria-label={`Copiar URL de ${clave.nombre}`}>
                <Copy size={16} aria-hidden="true" />Copiar URL
              </button>}
              {!clave.revocado_en && <button className="integration-revoke" type="button" disabled={ocupado !== null}
                onClick={() => void revocarClave(clave)} aria-label={`Revocar clave de ${clave.nombre}`}>Revocar</button>}
            </div></td>
          </tr>)}</tbody>
        </table>
      </div>}
      {claves.length === 0 && !errorClaves && <p>No hay claves registradas.</p>}
    </section>
    {seccion === 'consulta' && aviso && <Link to="/home/integraciones/bandeja">Ir a la bandeja de solicitudes</Link>}
    {seguimiento && <section className="integration-help integration-keys integration-keys-panel" aria-label="Consultas externas">
      <h2>{seccion === 'bandeja' ? 'Consultas en curso y por revisar' : 'Historial de consultas externas'}</h2>
      {errorHistorial && <p role="alert">{errorHistorial}</p>}
      {!historial && !errorHistorial && <p role="status">Cargando consultas...</p>}
      {historial?.consultas.length === 0 && <p>{seccion === 'bandeja' ? 'No hay consultas en curso ni con registros por revisar.' : 'No hay consultas registradas.'}</p>}
      {historial && historial.consultas.length > 0 && <div className="integration-table-scroll integration-query-table" tabIndex={0} role="region" aria-label="Tabla de consultas">
        <table>
          <thead><tr>
            <th scope="col">Fecha</th><th scope="col">Origen</th><th scope="col">Usuario</th>
            <th scope="col">Estado</th><th scope="col">HTTP</th><th scope="col">Resultado</th><th scope="col">Acciones</th>
          </tr></thead>
          <tbody>{historial.consultas.map(item => <Fragment key={item.id}>
          <tr>
            <td><time dateTime={item.fecha}>{new Date(item.fecha).toLocaleString('es-PE')}</time></td>
            <td className="integration-request-source">{item.host || 'Sin dominio'}</td><td>{item.usuario}</td>
            <td><span className="integration-query-status" data-status={item.estado}>
              {item.puede_reanudar ? 'Pausada' : estadosConsulta[item.estado]}
            </span></td>
            <td>{item.codigo > 0 ? item.codigo : '—'}</td>
            <td className="integration-query-result">
              {item.mensaje && <p>{item.mensaje}</p>}
              {Object.entries(item.resumen ?? {}).map(([clave, dato]) => <div key={clave}>
                <div className="integration-query-metrics" role="group" aria-label={tipos[clave as Tipo]}>
                  <span>{tipos[clave as Tipo]} recibidos<strong>{dato.recibidos}</strong></span>
                  <span>{dato.aplicacion ? 'Agregados' : dato.por_comparar !== undefined ? 'Por procesar' : 'Nuevos'}
                    <strong>{dato.aplicacion?.insertados ?? dato.por_comparar ?? dato.nuevos}</strong></span>
                </div>
                <p className="integration-query-meta">
                {dato.aplicacion ? <>{dato.aplicacion.actualizados} actualizados
                  &middot; {dato.aplicacion.repetidos} ya registrados &middot; {dato.aplicacion.omitidos} omitidos al aplicar</>
                  : dato.por_comparar === undefined && <>
                  {dato.cambios !== undefined && <>{dato.cambios} con cambios &middot; </>}
                  {dato.repetidos} {dato.cambios === undefined ? 'repetidos (conteo anterior)' : 'ya registrados'}
                  </>}
                {dato.por_comparar === undefined || dato.aplicacion ? ' · ' : ''}{dato.invalidos} inválidos
                {!!dato.duplicados_respuesta && <> &middot; {dato.duplicados_respuesta} duplicados en la misma respuesta</>}
                </p>
              </div>)}
              {Object.keys(item.registros).length > 0 && <div className="integration-query-metrics">
                {Object.entries(item.registros).map(([estado, cantidad]) => <span key={estado} data-state={estado}>
                  {estados[estado as Solicitud['estado']]}<strong>{cantidad}</strong>
                </span>)}
              </div>}
              <p className="integration-query-meta">{item.intentos} {item.intentos === 1 ? 'intento' : 'intentos'}
                {!!item.paginas_guardadas && <> &middot; {item.paginas_guardadas} {item.paginas_guardadas === 1 ? 'página guardada' : 'páginas guardadas'}</>}
              </p>
              {item.reintentar_en && <p>Próximo intento {new Date(item.reintentar_en).toLocaleString('es-PE')}</p>}
              {item.errores.length > 0 && <details>
                <summary>Ver filas inválidas</summary>
                <ul className="integration-error-list">{item.errores.map(fallo =>
                  <li key={`${fallo.tipo}-${fallo.fila}`}>{tipos[fallo.tipo]}, fila {fallo.fila}. {fallo.mensaje}</li>
                )}</ul>
              </details>}
            </td>
            <td><div className="integration-query-row-actions">
              {seccion === 'bandeja' && item.resumen?.clientes?.aplicacion_error &&
                <button type="button" disabled={ocupado !== null || Boolean(detalleAbierto && correccionSinGuardar === detalleAbierto)}
                  onClick={() => void aplicarLote(item.id)}>
                  Reintentar aplicación
                </button>}
              {seccion === 'bandeja' && Boolean(item.registros.PENDIENTE || item.registros.ERROR) && <button
                type="button" aria-expanded={consultaRevision === item.id}
                aria-controls={consultaRevision === item.id ? `revision-${item.id}` : undefined}
                onClick={() => alternarRevision(item.id, item.pendientes_por_tipo)}>
                {consultaRevision === item.id ? '▴ Cerrar registros' : '▾ Ver registros'}
              </button>}
              {seccion === 'historial' && <button type="button" aria-expanded={consultaAbierta === item.id}
                aria-controls={consultaAbierta === item.id ? `historial-${item.id}` : undefined}
                onClick={() => {
                  setPaginaDetalle(1)
                  setConsultaAbierta(consultaAbierta === item.id ? null : item.id)
                }}>
                {consultaAbierta === item.id ? '▴ Cerrar detalle' : '▾ Ver detalle'}
              </button>}
              {item.tiene_siguiente && <button type="button" disabled={ocupado !== null}
                onClick={() => void solicitar(item.id)}>Solicitar siguiente página</button>}
              {item.puede_reanudar && <details>
                <summary>Reanudar consulta</summary>
                <form onSubmit={evento => {
                  evento.preventDefault()
                  const datos = new FormData(evento.currentTarget)
                  void reanudarConsulta(item.id, String(datos.get('clave') ?? '').trim())
                }}>
                  <label>Nueva clave externa (opcional) <input name="clave" type="password" autoComplete="off" maxLength={2048} /></label>
                  <button type="submit" disabled={ocupado !== null}>Continuar desde la última página</button>
                </form>
              </details>}
            </div></td>
          </tr>
          {seccion === 'bandeja' && consultaRevision === item.id && Boolean(item.registros.PENDIENTE || item.registros.ERROR) &&
            <tr><td colSpan={7}>{tablaRevision}</td></tr>}
          {seccion === 'historial' && consultaAbierta === item.id && <tr><td colSpan={7}>
            <section id={`historial-${item.id}`} className="integration-history-detail" aria-label="Detalle de la consulta">
              {detalleHistorial?.id !== item.id && <p role="status">Cargando detalle...</p>}
              {detalleHistorial?.id === item.id && detalleHistorial.error && <p role="alert">{detalleHistorial.error}</p>}
              {detalleHistorial?.id === item.id && detalleHistorial.datos && <>
                <TablaHistorial key={item.id} registros={detalleHistorial.datos.registros} />
                {(paginaDetalle > 1 || detalleHistorial.datos.hay_mas) &&
                  <nav aria-label="Paginación de registros">
                    <button type="button" disabled={paginaDetalle === 1} onClick={() => {
                      setDetalleHistorial(null)
                      setPaginaDetalle(pagina => pagina - 1)
                    }}>Anterior</button>
                    <span>Página {paginaDetalle}</span>
                    <button type="button" disabled={!detalleHistorial.datos.hay_mas} onClick={() => {
                      setDetalleHistorial(null)
                      setPaginaDetalle(pagina => pagina + 1)
                    }}>Siguiente</button>
                  </nav>}
              </>}
            </section>
          </td></tr>}
          </Fragment>)}</tbody>
        </table>
      </div>}
      {(paginaHistorial > 1 || historial?.hay_mas) && <nav aria-label="Paginación de consultas">
        <button type="button" disabled={paginaHistorial === 1} onClick={() => setPaginaHistorial(valor => valor - 1)}>Anterior</button>
        <span>Página {paginaHistorial}</span>
        <button type="button" disabled={!historial?.hay_mas} onClick={() => setPaginaHistorial(valor => valor + 1)}>Siguiente</button>
      </nav>}
    </section>}
    {seccion === 'bandeja' && historial && Object.keys(historial.entradas_pendientes ?? {}).length > 0 &&
      <section className="integration-help" aria-label="Envíos directos">
        <div className="integration-toolbar">
          <h2>Envíos directos por API</h2>
          <button type="button" aria-expanded={consultaRevision === 'entrada'}
            aria-controls={consultaRevision === 'entrada' ? 'revision-entrada' : undefined}
            onClick={() => alternarRevision('entrada', historial.entradas_pendientes)}>
            {consultaRevision === 'entrada' ? '▴ Cerrar registros' : '▾ Ver registros'}
          </button>
        </div>
        {consultaRevision === 'entrada' && tablaRevision}
      </section>}
    {error && <p role="alert">{error}</p>}
    {aviso && <p role="status">{aviso}</p>}
  </section>
}
