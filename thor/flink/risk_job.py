"""按租户和事件时间聚合 run-events-json，向 risk-metrics 写入七项 JSON 指标。

在 Flink 镜像中提交到会话集群。作业读取 Kafka 的最新偏移量，启动后
再写入测试事件。指标计算与序列化由同目录下的 metrics_transform.py 提供。

    flink run --detached --jobmanager flink-jobmanager:8081 \
        --python /opt/jobs/risk_job.py \
        -- --kafka-bootstrap kafka:29092 --source-topic run-events-json
"""
import argparse
import logging
import os
import sys

# 提交端从镜像加载同目录模块，TaskManager 通过 add_python_file 获取它。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pyflink.common import Duration, Time, Types, WatermarkStrategy
from pyflink.common.serialization import SimpleStringSchema
from pyflink.common.watermark_strategy import TimestampAssigner
from pyflink.datastream import StreamExecutionEnvironment
from pyflink.datastream.connectors.kafka import (
    DeliveryGuarantee, KafkaOffsetsInitializer, KafkaRecordSerializationSchema,
    KafkaSink, KafkaSource)
from pyflink.datastream.functions import ProcessWindowFunction
from pyflink.datastream.window import TumblingEventTimeWindows

from metrics_transform import (aggregate_metrics, build_metric_records,
                                parse_event, serialize_metric_record)

log = logging.getLogger("flink.risk")


class EventTimestampAssigner(TimestampAssigner):
    def extract_timestamp(self, value, record_timestamp: int) -> int:
        # parse_event 返回的第二个字段是原始事件的 ts_ms。
        return value[1]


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

    # PyFlink 1.18 的 with_idleness 会返回新策略，须最后绑定时间戳提取器。
    wm = (WatermarkStrategy
          .for_bounded_out_of_orderness(Duration.of_seconds(10))
          .with_idleness(Duration.of_seconds(30))
          .with_timestamp_assigner(EventTimestampAssigner()))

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
