import logging
from langchain_core.tools import tool
from backend.database import select_warranty
from datetime import date

logger = logging.getLogger(__name__)

def make_warranty(redis_client,pool):
    logger.info("make_warranty初始化完成")
    @tool
    async def check_warranty(sn_code : str):
        """根据产品SN码查询质保状态。

        Args:
            sn_code: 产品序列号，如 "SN20240815XXXXX"

        Returns:
            {"in_warranty": bool, "expire_date": "2026-08-15", "message": "在保/已过期/SN码不存在"}
        """

        expire_date = await redis_client.get(f"warranty_{sn_code}")# redis有设置默认值之类吗.就是想到redis就是一个个键值对,依据键查询值,如果查的键或值不存在呢,会有一个设置默认值的做法吗:没有,返回None
        if expire_date is None:
            expire_date =await select_warranty(pool,sn_code)
            expire_date = str(expire_date)
            if expire_date is not None:
                await redis_client.setex(f"warranty_{sn_code}",3600,expire_date)
            else:
                return {
                    "in_warranty": False,
                    "expire_date": None,
                    "message": "SN码不存在"}

        today = date.today()
        expire = date.fromisoformat(str(expire_date))
        if expire < today:
            return {
                "in_warranty": False,
                "expire_date": expire_date,
                "message": "已过期",

            }
        else:
            return {
                "in_warranty": True,
                "expire_date": expire_date,
                "message": "在保",
            }

    return check_warranty



