"""RabbitMQ publishers for the storage app.

The analyze message is reproduced byte-identically from the legacy producer
(``legacy/application/models/RabbitMq.php::publishMediaAnalyze``): key order,
the ``options`` shape (empty object when the row has no track type), the
``airtime-uploads`` topic exchange, and a text/plain persistent message with
an empty routing key. Parity is asserted against a golden payload built from
that source in the tests - the same captured-fixture discipline as the
notification publishers.

Requeue safety rule (do not "fix" this): paths are derived FROM THE DATABASE
ROW - tmp_file_path is the row's current file, import_directory its parent,
original_filename its basename. That makes the pipeline's organise_file step
hit its ``samefile`` fast path and return untouched: re-analyzing an
already-imported file never moves or renames it. Deriving these from any
other source (upload cache, filename history) reintroduces path churn and
uuid suffixes across the library.
"""

import json
from pathlib import Path

import pika
from django.conf import settings

from .models import File

ANALYZE_EXCHANGE = "airtime-uploads"


def build_analyze_message(file: File) -> dict:
    path = Path(settings.CONFIG.storage.path) / (file.filepath or "")
    options: dict = {}
    library = file.library
    if library is not None:
        options = {"analyze_cue_points": bool(library.analyze_cue_points)}
    return {
        "file_id": file.id,
        "tmp_file_path": str(path),
        "import_directory": str(path.parent),
        "original_filename": path.name,
        "options": options,
    }


def publish_analyze_files(files: list[File]) -> int:
    """Publish one analyze message per file; returns the count published."""
    if not files:
        return 0

    config = settings.CONFIG.rabbitmq
    parameters = pika.ConnectionParameters(
        host=config.host,
        port=config.port,
        virtual_host=config.vhost,
        credentials=pika.PlainCredentials(config.user, config.password),
    )
    connection = pika.BlockingConnection(parameters)
    try:
        channel = connection.channel()
        channel.exchange_declare(
            ANALYZE_EXCHANGE, exchange_type="topic", durable=True, auto_delete=False
        )
        for file in files:
            channel.basic_publish(
                exchange=ANALYZE_EXCHANGE,
                routing_key="",
                body=json.dumps(build_analyze_message(file)),
                properties=pika.BasicProperties(
                    content_type="text/plain",
                    delivery_mode=pika.DeliveryMode.Persistent,
                ),
            )
    finally:
        connection.close()
    return len(files)
