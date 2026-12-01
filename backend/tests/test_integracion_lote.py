import os
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from sqlalchemy import text
from flask_jwt_extended import create_access_token

from app import create_app
from app.core.extensions import db
from app.modules.integraciones import external
from app.modules.integraciones.lotes import aplicar
from app.modules.integraciones.routes import ConsultaIntegracion, Solicitud, detalle, ejecutar_consulta, procesar_consulta


class PaginacionMasivaTests(TestCase):
    def test_acadesys_reduce_la_pagina_y_conserva_el_cursor(self):
        host = 'acadesys-api.onrender.com'
        ruta = '/api/integracion/v1/clientes'
        trabajo = SimpleNamespace(
            url=f'https://{host}{ruta}?limite=50', tipo='clientes', usuario=1, id_local=1,
            id=str(uuid4()), resumen={'todas_paginas': True}, clave_cifrada=None,
        )
        paginas = [
            (host, ruta, {'datos': [], 'paginacion': {'hayMas': True, 'siguienteCursor': '150'}}),
            external.RespuestaDemasiadoGrande('Página demasiado grande'),
            (host, ruta, {'datos': [], 'paginacion': {'hayMas': True, 'siguienteCursor': '175'}}),
            (host, ruta, {'datos': [], 'paginacion': {'hayMas': False}}),
        ]
        with create_app().app_context() as contexto, patch.dict(
            contexto.app.config, ACADESYS_API_TOKEN='clave-ficticia',
        ), patch('app.modules.integraciones.external.consultar', side_effect=paginas) as consultar, patch(
            'app.modules.integraciones.routes.db.session',
        ) as sesion:
            _, _, cursor = ejecutar_consulta(trabajo)
        self.assertIsNone(cursor)
        self.assertEqual(parse_qs(urlsplit(trabajo.url).query), {'limite': ['25']})
        self.assertEqual(sesion.flush.call_count, 3)
        self.assertEqual([parse_qs(urlsplit(c.args[0]).query) for c in consultar.call_args_list], [
            {'limite': ['50']}, {'limite': ['50'], 'cursor': ['150']},
            {'limite': ['25'], 'cursor': ['150']}, {'limite': ['25'], 'cursor': ['175']},
        ])

    def test_acadesys_se_detiene_cuando_un_solo_cliente_supera_el_limite(self):
        trabajo = SimpleNamespace(
            url='https://acadesys-api.onrender.com/api/integracion/v1/clientes?limite=2&cursor=150',
            tipo='clientes', clave_cifrada=None, resumen={'todas_paginas': True},
        )
        with create_app().app_context() as contexto, patch.dict(
            contexto.app.config, ACADESYS_API_TOKEN='clave-ficticia',
        ), patch(
            'app.modules.integraciones.external.consultar',
            side_effect=external.RespuestaDemasiadoGrande('Página demasiado grande'),
        ) as consultar:
            with self.assertRaises(external.RespuestaDemasiadoGrande):
                ejecutar_consulta(trabajo)
        self.assertEqual([parse_qs(urlsplit(c.args[0]).query) for c in consultar.call_args_list], [
            {'limite': ['2'], 'cursor': ['150']}, {'limite': ['1'], 'cursor': ['150']},
        ])

    def test_el_backend_sigue_tres_paginas_sin_consultar_el_catalogo_fila_a_fila(self):
        paginas = [
            ('origen.example', '/clientes', {
                'clientes': [{'nombre': f'Cliente {i}', 'tipo_documento': 'DNI',
                              'numero_documento': f'{810000 + i:08}', 'campo_del_origen': 'ignorado'}
                             for i in range(inicio, inicio + 100)],
                'paginacion': {'hayMas': inicio < 200, 'siguienteCursor': str(inicio + 100)},
            }) for inicio in (0, 100, 200)
        ]
        trabajo = SimpleNamespace(url='https://origen.example/clientes?limite=100', tipo='clientes',
                                  usuario=1, id_local=1, id=str(uuid4()), resumen={'todas_paginas': True},
                                  clave_cifrada=None)
        with create_app().app_context(), patch(
            'app.modules.integraciones.external.consultar', side_effect=paginas,
        ) as consultar, patch('app.modules.integraciones.routes.db.session') as sesion, patch(
            'app.modules.integraciones.routes.candidato_cliente',
            side_effect=AssertionError('El modo masivo no debe hacer consultas por cliente'),
        ), patch(
            'app.modules.integraciones.acadesys.mapear',
            side_effect=AssertionError('Una API genérica no debe usar el adaptador de AcadeSys'),
        ):
            resumen, errores, cursor = ejecutar_consulta(trabajo)
        self.assertEqual(resumen['clientes']['por_comparar'], 300)
        self.assertEqual(errores, [])
        self.assertIsNone(cursor)
        sesion.add.assert_not_called()
        self.assertEqual(sesion.execute.call_count, 3)
        for llamada in sesion.execute.call_args_list:
            parametros = llamada.args[0].compile().params
            self.assertEqual(len(parametros), 900)
            self.assertNotIn('campo_del_origen', parametros['datos_m0'])
            self.assertTrue(parametros['datos_m0']['numero_documento'].startswith('0'))
        self.assertEqual(sesion.flush.call_count, 3)
        self.assertEqual([parse_qs(urlsplit(c.args[0]).query).get('cursor') for c in consultar.call_args_list],
                         [None, ['100'], ['200']])


@skipUnless(os.getenv('LOCAL_SCOPE_TEST_DB') == '1', 'Requiere PostgreSQL temporal')
class ImportacionMasivaTests(TestCase):
    def test_avance_confirmado_sobrevive_y_reanuda_la_misma_consulta(self):
        from flask import current_app

        with create_app().app_context():
            self.assertEqual(db.session.scalar(text('SELECT current_database()')), 'barbarito_test')
            consulta = str(uuid4())
            primera = ('origen.example', '/clientes', {
                'clientes': [{'nombre': 'Sin documento en la primera página'}],
                'paginacion': {'hayMas': True, 'siguienteCursor': '100'},
            })
            segunda = ('origen.example', '/clientes', {
                'clientes': [{'nombre': 'Sin documento en la segunda página'}],
                'paginacion': {'hayMas': False},
            })
            migration = Path(__file__).resolve().parents[2] / 'database/migrations/20261201_integraciones_merge_clientes.sql'
            db.session.connection().exec_driver_sql(migration.read_text(encoding='utf8'))
            db.session.execute(text("""
                INSERT INTO public.integracion_consulta
                  (id,host,usuario,id_local,codigo,estado,url,tipo,ejecutar_en,resumen)
                VALUES (:id,'origen.example',1,1,0,'EN_COLA','https://origen.example/clientes',
                        'clientes',now(),CAST(:resumen AS jsonb))
            """), {'id': consulta, 'resumen': '{"todas_paginas":true}'})
            db.session.commit()
            try:
                with patch('app.modules.integraciones.external.consultar', return_value=primera) as buscar:
                    self.assertTrue(procesar_consulta())
                    buscar.assert_called_once()
                db.session.remove()
                with db.engine.connect() as conn:
                    self.assertEqual(conn.execute(text("""
                        SELECT estado,cursor FROM public.integracion_consulta WHERE id=:id
                    """), {'id': consulta}).one(), ('EN_COLA', '100'))
                    self.assertEqual(conn.scalar(text("""
                        SELECT count(1) FROM public.integracion_solicitud WHERE consulta_id=:id
                    """), {'id': consulta}), 1)
                with patch('app.modules.integraciones.external.consultar',
                           side_effect=external.RespuestaDemasiadoGrande('Página demasiado grande')):
                    self.assertTrue(procesar_consulta())
                db.session.remove()
                trabajo = db.session.get(ConsultaIntegracion, consulta)
                self.assertEqual((trabajo.estado, trabajo.cursor), ('FALLIDA', '100'))
                self.assertEqual(Solicitud.query.filter_by(consulta_id=consulta).count(), 1)
                current_app.config['JWT_SECRET_KEY'] = 'reanudar-consulta-clave-ficticia-32'
                headers = {'Authorization': 'Bearer ' + create_access_token(identity='1')}
                with current_app.test_client() as client, patch(
                    'app.modules.integraciones.routes.exigir_admin', return_value=1,
                ), patch('app.modules.integraciones.routes.local_actual', return_value=1):
                    resultado = client.post(f'/api/v1/integraciones/consultar/{consulta}/reanudar', headers=headers, json={})
                self.assertEqual(resultado.status_code, 202, resultado.json)
                with patch('app.modules.integraciones.external.consultar', return_value=segunda) as buscar:
                    self.assertTrue(procesar_consulta())
                self.assertEqual(parse_qs(urlsplit(buscar.call_args.args[0]).query)['cursor'], ['100'])
                db.session.remove()
                self.assertEqual(db.session.get(ConsultaIntegracion, consulta).resumen['_avance']['paginas'], 2)
                with patch('app.modules.integraciones.external.consultar') as buscar:
                    self.assertTrue(procesar_consulta())
                    buscar.assert_not_called()
                db.session.remove()
                filas = Solicitud.query.filter_by(consulta_id=consulta).all()
                self.assertEqual(len(filas), 2)
                self.assertEqual({fila.clave.rsplit(':', 1)[1] for fila in filas}, {'1', '2'})
                self.assertEqual(db.session.get(ConsultaIntegracion, consulta).estado, 'RESPONDIO')
            finally:
                db.session.rollback()
                db.session.execute(text('DELETE FROM public.integracion_solicitud WHERE consulta_id=:id'), {'id': consulta})
                db.session.execute(text('DELETE FROM public.integracion_consulta WHERE id=:id'), {'id': consulta})
                db.session.commit()

    def test_consulta_aplica_validos_y_deja_excepciones(self):
        with create_app().app_context():
            self.assertEqual(db.session.scalar(text('SELECT current_database()')), 'barbarito_test')
            migration = Path(__file__).resolve().parents[2] / 'database/migrations/20261201_integraciones_merge_clientes.sql'
            db.session.connection().exec_driver_sql(migration.read_text(encoding='utf8'))
            consulta = str(uuid4())
            db.session.execute(text("""
                INSERT INTO public.integracion_consulta
                  (id,host,usuario,id_local,codigo,estado,url,tipo,ejecutar_en,resumen)
                VALUES (:id,'origen.example',1,1,0,'EN_COLA','https://origen.example/clientes',
                        'clientes',now(),CAST(:resumen AS jsonb))
            """), {'id': consulta, 'resumen': '{"todas_paginas":true}'})
            datos = {'clientes': [
                {'nombre': 'Cliente elegible', 'tipo_documento': 'DNI', 'numero_documento': '08182460'},
                {'nombre': 'Cliente sin documento'},
            ]}
            with patch('app.modules.integraciones.external.consultar',
                       return_value=('origen.example', '/clientes', datos)) as buscar, patch.object(db.session, 'commit'):
                self.assertTrue(procesar_consulta())
                self.assertTrue(procesar_consulta())
                buscar.assert_called_once()
            filas = Solicitud.query.filter_by(consulta_id=consulta).all()
            self.assertEqual({fila.estado for fila in filas}, {'AGREGADO', 'PENDIENTE'})
            pendiente = next(fila for fila in filas if fila.estado == 'PENDIENTE')
            self.assertIn('documento', pendiente.mensaje)
            self.assertEqual(pendiente.eventos[-1]['accion'], 'pendiente_validacion')
            self.assertEqual(db.session.get(ConsultaIntegracion, consulta).resumen['clientes']['aplicacion'],
                             {'insertados': 1, 'actualizados': 0, 'repetidos': 0, 'omitidos': 1})
            db.session.rollback()

    def test_lote_de_301_filas_y_reintento(self):
        with create_app().app_context():
            self.assertEqual(db.session.scalar(text('SELECT current_database()')), 'barbarito_test')
            migration = Path(__file__).resolve().parents[2] / 'database/migrations/20261201_integraciones_merge_clientes.sql'
            db.session.connection().exec_driver_sql(migration.read_text(encoding='utf8'))
            consulta = str(uuid4())
            db.session.execute(text("""
                INSERT INTO public.integracion_consulta (id,host,usuario,id_local,codigo,estado)
                VALUES (:consulta,'origen-e2e',1,1,200,'RESPONDIO')
            """), {'consulta': consulta})
            db.session.execute(text("""
                INSERT INTO public.cliente_comercial
                    (id_cliente,id_local,nombre,tipo_persona,tipo_documento,numero_documento,email)
                VALUES (gen_random_uuid(),1,'Cliente 0','NATURAL','DNI','02000000','previo@example.invalid'),
                       (gen_random_uuid(),1,'Identidad anterior','NATURAL','DNI','02000001',NULL)
            """))
            clientes = [
                {'nombre': f'Cliente {i % 300}', 'tipo_documento': 'DNI',
                 'numero_documento': f'{2000000 + i % 300:08}', 'telefono': '+51 999 111 222'}
                for i in range(301)
            ]
            paginas = [
                ('origen.example', '/clientes', {
                    'clientes': clientes[inicio:inicio + 100],
                    'paginacion': {'hayMas': inicio < 300, 'siguienteCursor': str(inicio + 100)},
                }) for inicio in range(0, 301, 100)
            ]
            trabajo = SimpleNamespace(url='https://origen.example/clientes?limite=100', tipo='clientes',
                                      usuario=1, id_local=1, id=consulta, resumen={'todas_paginas': True},
                                      clave_cifrada=None)
            with patch('app.modules.integraciones.external.consultar', side_effect=paginas):
                resumen, errores, cursor = ejecutar_consulta(trabajo)
            self.assertEqual(resumen['clientes']['por_comparar'], 301)
            self.assertEqual(errores, [])
            self.assertIsNone(cursor)
            self.assertEqual(aplicar(consulta, 1, 1), {'insertados': 298, 'actualizados': 1, 'repetidos': 1, 'omitidos': 1})
            actualizado = Solicitud.query.filter_by(consulta_id=consulta, estado='ACTUALIZADO').one()
            self.assertEqual(actualizado.eventos[-1]['campos'], ['telefono'])
            self.assertEqual(aplicar(consulta, 1, 1), {'insertados': 0, 'actualizados': 0, 'repetidos': 0, 'omitidos': 1})
            self.assertEqual(db.session.execute(text("""
                SELECT nombre, telefono FROM public.cliente_comercial WHERE numero_documento='02000001'
            """)).one(), ('Identidad anterior', None))
            self.assertIn('contradictorios', db.session.scalar(text("""
                SELECT mensaje FROM public.integracion_solicitud
                WHERE consulta_id=:consulta AND estado='PENDIENTE'
            """), {'consulta': consulta}))
            db.session.execute(text("""
                UPDATE public.integracion_solicitud SET estado='PENDIENTE' WHERE consulta_id=:consulta
            """), {'consulta': consulta})
            self.assertEqual(aplicar(consulta, 1, 1), {'insertados': 0, 'actualizados': 0, 'repetidos': 300, 'omitidos': 1})
            self.assertEqual(db.session.scalar(text("""
                SELECT email FROM public.cliente_comercial WHERE numero_documento='02000000'
            """)), 'previo@example.invalid')
            from flask import current_app

            current_app.config['JWT_SECRET_KEY'] = 'conflicto-pruebas-clave-ficticia-32'
            token = create_access_token(identity='1')
            headers = {'Authorization': f'Bearer {token}'}
            with current_app.test_client() as client, patch(
                'app.modules.integraciones.routes.exigir_admin', return_value=1,
            ), patch('app.modules.integraciones.routes.local_actual', return_value=1), patch.object(db.session, 'commit'):
                for decision, solicitado, anterior in (
                    ('personas_distintas', '02000001', '02009999'),
                    ('mismo_cliente', '02000002', None),
                ):
                    if anterior is None:
                        db.session.execute(text("""
                            UPDATE public.cliente_comercial SET nombre='Nombre incorrecto'
                            WHERE numero_documento=:documento
                        """), {'documento': solicitado})
                        db.session.execute(text("""
                            UPDATE public.integracion_solicitud SET estado='PENDIENTE'
                            WHERE consulta_id=:consulta AND datos->>'numero_documento'=:documento
                        """), {'consulta': consulta, 'documento': solicitado})
                    item = Solicitud.query.filter_by(consulta_id=consulta, estado='PENDIENTE').one()
                    vista = detalle(item, comparar=True)
                    self.assertTrue(vista['conflicto_nombre'])
                    ruta = f'/api/v1/integraciones/bandeja/{item.id}/resolver-conflicto'
                    cuerpo = {'decision': decision, 'documento_existente': anterior}
                    self.assertEqual(client.post(ruta, headers=headers, json=cuerpo).status_code, 409)
                    respuesta = client.post(ruta, headers=headers, json={**cuerpo, 'revision': vista['revision']})
                    self.assertEqual(respuesta.status_code, 200, respuesta.json)
                    self.assertEqual(respuesta.json['estado'], 'AGREGADO' if anterior else 'ACTUALIZADO')
                    if anterior:
                        self.assertEqual(db.session.scalar(text("""
                            SELECT nombre FROM public.cliente_comercial WHERE numero_documento=:documento
                        """), {'documento': anterior}), 'Identidad anterior')
            db.session.rollback()
