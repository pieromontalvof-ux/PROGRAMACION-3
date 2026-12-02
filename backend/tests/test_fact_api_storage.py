from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from app.modules.facturacion import worker


class FactApiStorageTest(unittest.TestCase):
    job = {
        'id_operacion': 'operacion', 'lease_token': 'intento',
        'id_local': 3, 'nombre_local': 'Sheraton', 'origen': 'VENTA',
        'payload': {'fecha': '2026-12-02', 'tipo': '01', 'total': '125.00'},
    }

    def test_worker_that_lost_its_lease_does_not_publish(self):
        from app.modules.facturacion import repository
        publish = Mock()
        with patch.object(repository.db, 'session') as session:
            session.execute.return_value.scalar.return_value = None
            saved = repository.finish({**self.job, 'intentos': 1}, 'COMPLETADO', 200, 1,
                                      document={'numero': 'F003-001'}, publish_files=publish)
        self.assertFalse(saved)
        publish.assert_not_called()

    def test_pdf_and_demo_xml_share_a_dated_private_directory(self):
        client = Mock()
        with patch.dict(os.environ, {
            'FACT_API_S3_BUCKET': 'test', 'FACT_API_S3_ENDPOINT': 'https://test.example/storage/v1/s3',
            'FACT_API_S3_REGION': 'test-region', 'FACT_API_S3_ACCESS_KEY_ID': 'access',
            'FACT_API_S3_SECRET_ACCESS_KEY': 'secret',
        }), patch('app.modules.facturacion.storage.s3_client', return_value=client):
            pdf = worker.persist_pdf(self.job, 'A4', b'%PDF-test', 'F003-001')
            xml = worker.persist_demo_xml(self.job, 'F003-001')
        self.assertEqual(Path(pdf['path']).parent, Path(xml['path']).parent)
        self.assertIn('/2026/12/02/Sheraton/facturas/', pdf['path'])
        self.assertTrue(pdf['path'].endswith('/F003-001/A4.pdf'))
        self.assertTrue(xml['path'].endswith('/F003-001/comprobante-demo.xml'))
        self.assertEqual(xml['format'], 'XML')
        body = client.put_object.call_args.kwargs['Body']
        self.assertEqual(ElementTree.fromstring(body).attrib['ambiente'], 'DEMO')

    def test_private_xml_download_reads_the_registered_key(self):
        from app.modules.facturacion.storage import read_document
        stream = BytesIO(b'<comprobante/>')
        client = Mock()
        client.get_object.return_value = {'Body': stream}
        with patch.dict(os.environ, {'FACT_API_S3_BUCKET': 'test'}), patch(
            'app.modules.facturacion.storage.configured_client', return_value=client
        ):
            self.assertEqual(read_document('s3://test/2026/12/02/Sheraton/venta.xml', 14), b'<comprobante/>')
        client.get_object.assert_called_once_with(Bucket='test', Key='2026/12/02/Sheraton/venta.xml')
        self.assertTrue(stream.closed)

    def test_existing_pdf_is_read_from_local_disk_even_with_bucket_configured(self):
        from app.modules.facturacion.storage import read_document
        with TemporaryDirectory() as directory, patch.dict(os.environ, {
            'FACT_API_DOCUMENTS_DIR': directory, 'FACT_API_S3_BUCKET': 'test',
        }):
            Path(directory, 'legacy.pdf').write_bytes(b'%PDF-old')
            self.assertEqual(read_document('legacy.pdf', 8), b'%PDF-old')
