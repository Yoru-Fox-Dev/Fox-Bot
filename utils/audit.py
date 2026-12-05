import logging

logger = logging.getLogger("night_fox.audit")

def log_operation(name: str, *, actor_id: int | None = None, guild_id: int | None = None, detail: str = "") -> None:
    logger.info("operation=%s actor=%s guild=%s detail=%s", name, actor_id, guild_id, detail)
