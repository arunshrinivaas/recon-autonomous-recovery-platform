import logging
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import TopicAlreadyExistsError

from backend.app.models.outbox import OutboxEvent

logger = logging.getLogger("recon.kafka.topics")

RECON_TOPICS = (
    "recon.transactions.events",
    "recon.orders.events",
    "recon.recoveries.events",
    "recon.dlq.events",
)


def route_topic(event_type: str) -> str:
    et = (event_type or "").upper()
    if et.startswith("ORDER") or et.startswith("ORDER."):
        return "recon.orders.events"
    if et.startswith("RECOVERY") or et.startswith("RECOVERY."):
        return "recon.recoveries.events"
    if et.startswith("DLQ"):
        return "recon.dlq.events"
    return "recon.transactions.events"


def select_event_key(event: OutboxEvent, payload: dict) -> str:
    """Stable partition key preserving ordering per transaction / aggregate."""
    return str(payload.get("transaction_id") or event.aggregate_id or event.id)


async def ensure_recon_topics(
    bootstrap_servers: str,
    partitions: int = 3,
    replication_factor: int = 1,
) -> list[str]:
    admin = AIOKafkaAdminClient(bootstrap_servers=bootstrap_servers)
    await admin.start()
    try:
        existing = set(await admin.list_topics())
        to_create = [
            NewTopic(
                name=topic,
                num_partitions=partitions,
                replication_factor=replication_factor,
            )
            for topic in RECON_TOPICS
            if topic not in existing
        ]
        if to_create:
            try:
                await admin.create_topics(new_topics=to_create, validate_only=False)
                logger.info("Created Kafka topics: %s", [t.name for t in to_create])
            except TopicAlreadyExistsError:
                pass
        return list(RECON_TOPICS)
    finally:
        await admin.close()
