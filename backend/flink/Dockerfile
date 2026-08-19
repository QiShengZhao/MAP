# PyFlink 运行镜像：官方 Flink + Python 环境 + 作业代码
FROM flink:1.18.1-scala_2.12-java11

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-pip python3-dev build-essential curl openjdk-11-jdk-headless && \
    ln -sf /usr/bin/python3 /usr/bin/python && \
    rm -rf /var/lib/apt/lists/*

# The upstream Flink image sets JAVA_HOME to its JRE path. PyFlink's pemja
# build needs the JDK headers. Resolve the apt-installed JDK from javac so the
# image remains usable on both arm64 (Apple Silicon) and amd64 (CI/Linux).
RUN JDK_HOME="$(dirname "$(dirname "$(readlink -f "$(command -v javac)")")")" && \
    ln -s "$JDK_HOME" /opt/jdk
ENV JAVA_HOME=/opt/jdk
ENV PATH=${JAVA_HOME}/bin:${PATH}

RUN pip3 install --no-cache-dir apache-flink==1.18.1

RUN curl -fsSL -o /opt/flink/lib/flink-sql-connector-kafka-3.1.0-1.18.jar \
    https://repo1.maven.org/maven2/org/apache/flink/flink-sql-connector-kafka/3.1.0-1.18/flink-sql-connector-kafka-3.1.0-1.18.jar

RUN curl -fsSL -o /opt/flink/lib/flink-s3-fs-hadoop-1.18.1.jar \
    https://repo1.maven.org/maven2/org/apache/flink/flink-s3-fs-hadoop/1.18.1/flink-s3-fs-hadoop-1.18.1.jar

COPY backend/flink/configure-flink.sh /opt/flink/configure-flink.sh
RUN chmod +x /opt/flink/configure-flink.sh

COPY backend/flink/risk_job.py /opt/jobs/risk_job.py
COPY backend/flink/metrics_transform.py /opt/jobs/metrics_transform.py

# The compose checkpoint volume is mounted at runtime.  Seed the mount point
# with the Flink service user's ownership so a newly-created named volume is
# writable by the non-root `flink` user (existing volumes are repaired by the
# deployment check once).
RUN mkdir -p /opt/flink/checkpoints && \
    chown -R flink:flink /opt/flink/checkpoints /opt/jobs
