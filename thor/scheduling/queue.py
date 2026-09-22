import json
from thor_platform.redis_client import redis_client

STREAM, GROUP = "agent:run:queue", "workers"
PENDING_IDLE_MS = 10 * 60 * 1000
DISPATCH_TTL_SECONDS = 7 * 24 * 60 * 60

ENQUEUE_LUA = """
if ARGV[3] == '1' and redis.call('exists', KEYS[3]) == 1 then
  return -1
end
if redis.call('exists', KEYS[2]) == 1 then
  return 0
end
local entry_id = redis.call('xadd', KEYS[1], '*', 'data', ARGV[1])
redis.call('set', KEYS[2], entry_id, 'EX', ARGV[2])
return entry_id
"""

COMPLETE_LUA = """
local acked = redis.call('xack', KEYS[1], ARGV[1], ARGV[2])
if acked == 1 then
  redis.call('xdel', KEYS[1], ARGV[2])
  if redis.call('get', KEYS[2]) == ARGV[2] then
    redis.call('del', KEYS[2])
  end
end
return acked
"""

class RunQueue:
    @staticmethod
    def dispatch_key(run_id, dispatch_generation=0, *, kind="run",
                     resume=False, manual_resume=False):
        generation = int(dispatch_generation or 0)
        if generation < 0:
            raise ValueError("dispatch generation cannot be negative")
        mode = (
            "manual_resume" if manual_resume
            else "system_resume" if resume
            else "initial")
        return (
            f"execution:dispatch:{kind}:{run_id}:generation:{generation}:"
            f"mode:{mode}")

    @staticmethod
    async def ensure_group():
        try:
            await redis_client.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except Exception:
            pass

    @staticmethod
    async def enqueue(tenant_id, run_id, workspace_id="", resume=False,
                      kind="run", application_id="", dispatch_generation=0,
                      defer_if_locked=False, manual_resume=False):
        """Return True when added, False when present, None when lock-fenced."""
        generation = int(dispatch_generation or 0)
        if generation < 0:
            raise ValueError("dispatch generation cannot be negative")
        if kind == "run":
            valid_run_dispatch = (
                (not resume and not manual_resume and generation == 0)
                or (resume and manual_resume and generation == 0)
                or (resume and not manual_resume and generation > 0)
            )
            if not valid_run_dispatch:
                raise ValueError("invalid run dispatch resume mode")
        elif manual_resume and (
                not resume or kind != "workflow" or generation != 0):
            raise ValueError(
                "manual resume requires a generation-zero workflow resume")
        payload = json.dumps({
            "tenant_id": tenant_id, "run_id": run_id,
            "workspace_id": workspace_id, "resume": resume, "kind": kind,
            "application_id": application_id,
            "dispatch_generation": generation,
            "manual_resume": bool(manual_resume),
        })
        result = await redis_client.eval(
            ENQUEUE_LUA, 3, STREAM,
            RunQueue.dispatch_key(
                run_id, generation, kind=kind, resume=resume,
                manual_resume=manual_resume),
            f"lock:run:{run_id}", payload, DISPATCH_TTL_SECONDS,
            "1" if defer_if_locked else "0")
        if result in (-1, b"-1", "-1"):
            return None
        return result not in (0, b"0", "0")

    @staticmethod
    async def consume(consumer):
        await RunQueue.ensure_group()
        while True:
            resp = await redis_client.xreadgroup(
                GROUP, consumer, {STREAM: ">"}, count=1, block=5000)
            if not resp:
                continue
            for _stream, entries in resp:
                for entry_id, fields in entries:
                    yield entry_id, json.loads(fields["data"])

    @staticmethod
    async def claim_stale(consumer, count=10):
        await RunQueue.ensure_group()
        try:
            _, entries, _ = await redis_client.xautoclaim(
                STREAM, GROUP, consumer, min_idle_time=PENDING_IDLE_MS,
                start_id="0-0", count=count)
            return [(eid, json.loads(f["data"])) for eid, f in entries if f]
        except Exception:
            return []

    @staticmethod
    async def ack(entry_id):
        await redis_client.xack(STREAM, GROUP, entry_id)

    @staticmethod
    async def mark_consumed(run_id, dispatch_generation=0, *, kind="run",
                            resume=False, manual_resume=False):
        await redis_client.delete(RunQueue.dispatch_key(
            run_id, dispatch_generation, kind=kind, resume=resume,
            manual_resume=manual_resume))

    @staticmethod
    async def complete(entry_id, run_id, dispatch_generation=0, *, kind="run",
                       resume=False, manual_resume=False):
        """Atomically ACK and remove one handled delivery and its marker."""
        result = await redis_client.eval(
            COMPLETE_LUA, 2, STREAM,
            RunQueue.dispatch_key(
                run_id, dispatch_generation, kind=kind, resume=resume,
                manual_resume=manual_resume),
            GROUP, entry_id)
        return result in (1, b"1", "1")

    @staticmethod
    async def delivery_exists(run_id, dispatch_generation=0, *, kind="run",
                              resume=False, manual_resume=False):
        return bool(await redis_client.exists(RunQueue.dispatch_key(
            run_id, dispatch_generation, kind=kind, resume=resume,
            manual_resume=manual_resume)))
