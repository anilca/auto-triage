"""Read Service Bus DLQ metadata without receiving or settling messages."""

import re
from collections import Counter
from datetime import datetime

from azure.identity import AzureCliCredential
from azure.servicebus import ServiceBusClient, ServiceBusSubQueue, TransportType


def inspect_queue(bus, target, start: datetime, end: datetime, log_ids: set[str]):
    name = target["namespace"]
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]{4,48}[a-zA-Z0-9]", name):
        raise ValueError("Invalid Service Bus namespace")
    reasons = Counter()
    matched = set()
    seen = set()
    scanned = 0
    cursor = 0
    with (
        AzureCliCredential(subscription=target["account"]) as credential,
        ServiceBusClient(
            name + ".servicebus.windows.net",
            credential,
            transport_type=TransportType.AmqpOverWebsocket,
            retry_total=0,
        ) as client,
        client.get_subscription_receiver(
            bus["topic"],
            bus["subscription"],
            sub_queue=ServiceBusSubQueue.DEAD_LETTER,
            prefetch_count=0,
        ) as receiver,
    ):
        for _ in range(40):
            page = receiver.peek_messages(
                max_message_count=100, sequence_number=cursor, timeout=12
            )
            if not page:
                break
            if page[-1].sequence_number < cursor:
                raise RuntimeError("Peek cursor stalled")
            for msg in page:
                scanned += 1
                if start <= msg.enqueued_time_utc <= end:
                    key = str(msg.message_id)
                    seen.add(key)
                    if key in log_ids:
                        matched.add(key)
                    reason = msg.dead_letter_reason
                    if reason not in (
                        "MaxDeliveryCountExceeded",
                        "TTLExpiredException",
                        "MaxTransferHopCountExceeded",
                    ):
                        reason = "Other"
                    reasons[(reason, msg.delivery_count)] += 1
            cursor = page[-1].sequence_number + 1
        else:
            raise RuntimeError("Peek limit reached")
    detail = ", ".join(
        f"{n} {reason} ({deliveries} deliveries)"
        for (reason, deliveries), n in reasons.most_common(5)
    )
    return (
        f"Azure · {name} · {scanned} current DLQ entries inspected. "
        f"{len(seen)} distinct IDs enqueued in the alert window. {len(matched)} matched the {len(log_ids)} distinct log IDs. {detail}"
    ).strip()
