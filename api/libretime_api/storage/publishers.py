"""RabbitMQ publishers for the storage app.

The analyze message is reproduced byte-identically from the legacy producer
(``legacy/application/models/RabbitMq.php::publishMediaAnalyze``): key order,
the ``options`` shape (empty object when the row has no track type), the
``airtime-uploads`` topic exchange, and a text/plain persistent message with
an empty routing key. Parity is asserted against a golden payload built from
that source in the tests - the same captured-fixture discipline as the
notification publishers.

Requeue safety contract: messages set ``options.skip_organize = true`` so
the pipeline analyzes the file IN PLACE. (An earlier revision of this note
claimed deriving paths from the database row was enough, via organise_file's
samefile fast path - a live-stack smoke disproved it within minutes:
organise_file builds its destination from artist/album METADATA, so a
requeued library file re-nests and moves out from under its row. The only
safe contract is the explicit flag; the analyzer PR that honors it is
paired with this one. tmp_file_path/import_directory/original_filename
still come from the row, so full_path round-trips to the same location.)

NOTE: with skip_organize the payload is a deliberate SUPERSET of the legacy
PHP message (additive options key; pydantic ignores unknown fields, so old
analyzers keep working and the new one gets the safety contract).
"""

import json
from pathlib import Path

import pika
from django.conf import settings

from .models import File

ANALYZE_EXCHANGE = "airtime-uploads"


def build_analyze_message(file: File) -> dict:
    path = Path(settings.CONFIG.storage.path) / (file.filepath or "")
    options: dict = {"skip_organize": True}
    library = file.library
    if library is not None:
        options["analyze_cue_points"] = bool(library.analyze_cue_points)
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
