"""Flink 实时风控指标聚合作业。

run-events ──keyBy(tenant_id)──> 1min 滚动窗口(允许 10s 乱序) ──> risk-metrics

risk-metrics 的落 Kafka 序列化形态是纯 JSON（``SimpleStringSchema`` +
``json.dumps``），**不是** Confluent Avro wire format——``eventbus/
schemas.py`` 的 ``SUBJECTS["risk-metrics-value"] = RISK_METRIC_V1`` 只是
schema registry 的声明性契约，全仓没有任何一处对这个 subject 调用过
``avro_encode()``（跟 ``run-events-value``/``domain-events-value`` 不同，
后两者是真实 Avro，见 ``eventbus/bus.py``/``analytics/ingest/
test_producer.py``）；``app.eventbus.risk_consumer.py`` 直接
``json.loads(m.value)`` 消费本 topic 也是证据——如果是真 Avro，这行代码
每条消息都会抛异常。3A4 给 risk-metrics 接 Doris 时，据此不新开一个
"risk-metrics-json" 桥接 topic（不像 domain-events 那样需要桥接——
domain-events 是真 Avro，risk-metrics 不是），直接对现有 ``risk-metrics``
topic 建 format=json 的 routine load 即可，详见
``backend/analytics/ingest/routine_load.py`` 与
``docs/phase3/adr/ADR-02-doris-table-model.md``。

聚合算法（parse_event / 7 指标计算 / 记录展开）拆在
``metrics_transform.py``——纯函数，不依赖 pyflink，供
``integration/legacy/backend_tests/test_flink_metrics_sink.py`` 脱离 pyflink 直接单测（pyflink
是几百 MB 的重依赖，只在本 Dockerfile 构建出的运行镜像里装，测试 venv/CI
都没有）。本文件只保留"怎么把这些纯函数接进 Flink DataStream API"的胶水
代码，计算逻辑不在这里重复。

提交:
  flink run -py flink/risk_job.py \
    -pyreq requirements-flink.txt \
    --kafka-bootstrap kafka:9092
"""
import argparse
import logging
import os
import sys

# metrics_transform.py 与本文件同目录（Dockerfile 把两个文件一起 COPY 到
# /opt/jobs/），显式把本文件所在目录塞进 sys.path——不依赖"flink run 的 cwd
# 恰好是这个目录"这种脆弱假设，也不依赖 PyFlink 的 -pyFiles 分发机制（Python
# UDF 走 cloudpickle 序列化，通常能把闭包引用的函数对象一并带到 TaskManager
# worker 进程，但 jobmanager/taskmanager 本就是同一份镜像构建出来的，两边
# 文件系统天然都有这个文件，走本地 import 更直接、行为更容易预判）。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pyflink.common import Duration, Time, Types, WatermarkStrategy
from pyflink.common.serialization import SimpleStringSchema
from pyflink.datastream import StreamExecutionEnvironment
from pyflink.datastream.connectors.kafka import (
    DeliveryGuarantee, KafkaOffsetsInitializer, KafkaRecordSerializationSchema,
    KafkaSink, KafkaSource)
from pyflink.datastream.functions import ProcessWindowFunction
from pyflink.datastream.window import TumblingEventTimeWindows

from metrics_transform import (aggregate_metrics, build_metric_records,
                                parse_event, serialize_metric_record)

log = logging.getLogger("flink.risk")


class AggregateWindow(ProcessWindowFunction):
    def process(self, key, ctx: ProcessWindowFunction.Context, elements):
        metrics = aggregate_metrics(elements)
        ws, we = ctx.window().start, ctx.window().end
        for record in build_metric_records(key, ws, we, metrics):
            yield serialize_metric_record(record)


def build_job(bootstrap: str, source_topic: str = "run-events-json",
              group: str = "flink-risk-agg"):
    env = StreamExecutionEnvironment.get_execution_environment()
    env.set_parallelism(2)
    env.enable_checkpointing(30_000)
    # 官方文档标准做法：显式把 metrics_transform.py 挂进 Flink 的 python 依赖
    # 分发机制，保证 UDF（AggregateWindow.process 内部调用的 aggregate_metrics
    # 等）在 TaskManager worker 进程里一定能 import 到——不完全依赖上面
    # sys.path 的本地文件系统假设（同镜像天然成立，但显式声明更不脆弱）。
    env.add_python_file(os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "metrics_transform.py"))

    source = (KafkaSource.builder()
              .set_bootstrap_servers(bootstrap)
              .set_topics(source_topic)
              .set_group_id(group)
              .set_starting_offsets(KafkaOffsetsInitializer.latest())
              .set_value_only_deserializer(SimpleStringSchema())
              .build())

    sink = (KafkaSink.builder()
            .set_bootstrap_servers(bootstrap)
            .set_record_serializer(
                KafkaRecordSerializationSchema.builder()
                .set_topic("risk-metrics")
                .set_value_serialization_schema(SimpleStringSchema())
                .build())
            .set_delivery_guarantee(DeliveryGuarantee.AT_LEAST_ONCE)
            .build())

    wm = (WatermarkStrategy
          .for_bounded_out_of_orderness(Duration.of_seconds(10))
          .with_timestamp_assigner(lambda e, _ts: e[1])
          .with_idleness(Duration.of_seconds(30)))

    (env.from_source(source, WatermarkStrategy.no_watermarks(), source_topic)
        .map(parse_event)
        .filter(lambda x: x is not None)
        .assign_timestamps_and_watermarks(wm)
        .key_by(lambda x: x[0], key_type=Types.STRING())
        .window(TumblingEventTimeWindows.of(Time.minutes(1)))
        .process(AggregateWindow(), output_type=Types.STRING())
        .sink_to(sink))

    return env


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    ap = argparse.ArgumentParser()
    ap.add_argument("--kafka-bootstrap", default="kafka:9092")
    ap.add_argument("--source-topic", default="run-events-json")
    args, _ = ap.parse_known_args()
    build_job(args.kafka_bootstrap, args.source_topic).execute("risk-metric-aggregation")
