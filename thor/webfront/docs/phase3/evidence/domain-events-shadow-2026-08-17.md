# domain-events 影子对比报告（3A1-3）

outbox 表（PG，唯一事实源，ADR-24）与 Kafka `domain-events` topic 实际消费到的记录逐条核对。每个 tick 落一段，同一天的多次运行追加在同一个文件里；窗口口径的已知局限见 `app/eventbus/domain_events_shadow.py` 模块 docstring。

## 2026-08-17T19:15:31.791434 -> 2026-08-17T19:35:31.791434 [DRIFT]

- outbox candidates (kafka_published_at in window): 0
- kafka records drained (group=domain-events-shadow): 4
- matched: 0
- missing_in_kafka: 0
- missing_in_outbox: 4
- mismatched_fields: 0
- missing_in_outbox ids: ['326813a2-f067-421a-9fee-fdb8d28ce4f7', '4f2ffc6c-ab4f-494c-b6f4-93bb630437d3', '6abbf739-5b3a-47cc-b561-2896e0fc604b', 'd748c9f8-3c26-41bc-a9f4-236362d70320']

## 2026-08-17T19:17:21.636220 -> 2026-08-17T19:37:21.636220 [matched]

- outbox candidates (kafka_published_at in window): 0
- kafka records drained (group=domain-events-shadow): 0
- matched: 0
- missing_in_kafka: 0
- missing_in_outbox: 0
- mismatched_fields: 0

## 2026-08-17T19:18:34.108938 -> 2026-08-17T19:38:34.108938 [matched]

- outbox candidates (kafka_published_at in window): 0
- kafka records drained (group=domain-events-shadow): 0
- matched: 0
- missing_in_kafka: 0
- missing_in_outbox: 0
- mismatched_fields: 0

## 2026-08-17T19:20:39.173382 -> 2026-08-17T19:40:39.173382 [matched]

- outbox candidates (kafka_published_at in window): 3
- kafka records drained (group=domain-events-shadow): 3
- matched: 3
- missing_in_kafka: 0
- missing_in_outbox: 0
- mismatched_fields: 0

## 2026-08-17T19:22:28.395795 -> 2026-08-17T19:42:28.395795 [DRIFT]

- outbox candidates (kafka_published_at in window): 5
- kafka records drained (group=domain-events-shadow): 2
- matched: 2
- missing_in_kafka: 3
- missing_in_outbox: 0
- mismatched_fields: 0
- missing_in_kafka ids: ['27ac4762-a20e-4a3f-a1b4-8d66f746fc88', 'da75dd3e-3ac2-4249-b444-c4be79f3627c', 'fd798fe5-410a-463c-a9d1-27adc9e49f35']
