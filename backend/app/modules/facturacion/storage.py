import os
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from flask import current_app


def storage_root():
    return Path(os.getenv('FACT_API_DOCUMENTS_DIR') or Path(current_app.instance_path) / 'fact_api_documents').resolve()


@lru_cache(maxsize=1)
def s3_client(endpoint, region, access_key, secret_key):
    import boto3
    from botocore.config import Config

    return boto3.client(
        's3', endpoint_url=endpoint, region_name=region,
        aws_access_key_id=access_key, aws_secret_access_key=secret_key,
        config=Config(signature_version='s3v4', s3={'addressing_style': 'path'},
                      connect_timeout=5, read_timeout=10, retries={'total_max_attempts': 1},
                      request_checksum_calculation='when_required', response_checksum_validation='when_required'),
    )


def configured_client():
    settings = tuple(os.getenv('FACT_API_S3_' + name, '').strip()
                     for name in ('ENDPOINT', 'REGION', 'ACCESS_KEY_ID', 'SECRET_ACCESS_KEY'))
    endpoint = urlsplit(settings[0])
    if (not all(settings) or endpoint.scheme != 'https' or not endpoint.hostname
            or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment):
        raise OSError('Configuración S3 de comprobantes incompleta o inválida.')
    return s3_client(*settings)


def upload_document(bucket, key, data, content_type):
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        configured_client().put_object(Bucket=bucket, Key=key, Body=data, ContentType=content_type)
    except (BotoCoreError, ClientError) as error:
        raise OSError('No se pudo guardar el comprobante en S3.') from error
    return f's3://{bucket}/{key}'


def read_document(reference, size, local_root=None):
    if not reference.startswith('s3://'):
        root = local_root or storage_root()
        path = (root / reference).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise FileNotFoundError
        with path.open('rb') as stream:
            return stream.read(size + 1)

    from botocore.exceptions import BotoCoreError, ClientError

    bucket, _, key = reference.removeprefix('s3://').partition('/')
    if not key or bucket != os.getenv('FACT_API_S3_BUCKET', '').strip():
        raise OSError('El bucket del comprobante no está configurado.')
    try:
        response = configured_client().get_object(Bucket=bucket, Key=key)
        with closing(response['Body']) as stream:
            return stream.read(size + 1)
    except ClientError as error:
        if error.response.get('Error', {}).get('Code') in ('NoSuchKey', '404', 'NotFound'):
            raise FileNotFoundError from None
        raise OSError('No se pudo leer el comprobante en S3.') from error
    except BotoCoreError as error:
        raise OSError('No se pudo leer el comprobante en S3.') from error
