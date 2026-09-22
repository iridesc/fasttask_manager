import os
import time
import asyncio
import httpx
import traceback
from tenacity import (
    AsyncRetrying,
    stop_after_attempt,
    wait_fixed,
    retry_if_exception_type,
)

from .base_manager import BaseManager


class AsyncManager(BaseManager):
    def __init__(
        self,
        host: str,
        protocol: str = "http",
        port: int = 80,
        tries: int = 5,
        delay: int = 3,
        logger=None,
        log_prefix: str = "",
        auth_user: str = "",
        auth_passwd: str = "",
        url_base_path: str = "",
        req_timeout: int = 30,
        simple_error_log=True,
        verify_ssl=False,
    ) -> None:
        super().__init__(
            host=host,
            protocol=protocol,
            port=port,
            tries=tries,
            delay=delay,
            logger=logger,
            log_prefix=log_prefix,
            auth_user=auth_user,
            auth_passwd=auth_passwd,
            url_base_path=url_base_path,
            req_timeout=req_timeout,
            simple_error_log=simple_error_log,
            verify_ssl=verify_ssl,
        )

    async def _req(
        self,
        path,
        data: dict = None,
        method="p",
        file: str = None,
        raw_resp: bool = False,
        tries=None,
        delay=None,
        req_timeout=None,
        logger=None,
        log_prefix=None,
        simple_error_log=None,
    ):
        params = self._prepare_req_params(
            tries=tries,
            delay=delay,
            req_timeout=req_timeout,
            logger=logger,
            log_prefix=log_prefix,
            simple_error_log=simple_error_log,
        )

        file_handle = None
        result = None

        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(params["tries"]),
            wait=wait_fixed(params["delay"]),
            retry=retry_if_exception_type((httpx.HTTPStatusError, httpx.RequestError)),
        ):
            with attempt:
                req_start = time.time()
                file_handle = None

                async with httpx.AsyncClient(
                    auth=self.auth,
                    timeout=params["req_timeout"],
                    verify=self.verify_ssl,
                    trust_env=False,
                ) as client:
                    req_params = {
                        "url": f"{self.url}{path}",
                        "timeout": params["req_timeout"],
                    }

                    post_kwargs = {}

                    try:
                        if method == "p":
                            if file:
                                file_handle = open(file, "rb")
                                post_kwargs["files"] = {"file": file_handle}
                            r = await client.post(
                                json=data, **req_params, **post_kwargs
                            )
                        elif method == "g":
                            r = await client.get(params=data, **req_params)
                        else:
                            raise ValueError("method must be p or g")

                        params["logger"].debug(
                            f"{params['log_prefix']}: url={req_params['url']} status_code={r.status_code} cost={round(time.time() - req_start)}s resp_data={r.content[:200] if raw_resp else r.content}"
                        )

                        r.raise_for_status()

                    except Exception as e:
                        error = (
                            str(e)
                            if params["simple_error_log"]
                            else traceback.format_exc()
                        )
                        params["logger"].info(
                            f"{params['log_prefix']}: url={req_params['url']} cost={round(time.time() - req_start)}s error={error}"
                        )
                        raise e
                    finally:
                        if file_handle:
                            file_handle.close()

                result = r if raw_resp else r.json()

        return result

    async def download(self, file_name, local_path, **kwargs):
        req_params = self._prepare_req_params(**kwargs)

        async with httpx.AsyncClient(
            auth=self.auth,
            timeout=req_params["req_timeout"],
            verify=self.verify_ssl,
            trust_env=False,
        ) as client:
            async with client.stream(
                "GET",
                f"{self.url}/download",
                params={"file_name": file_name},
            ) as r:
                r.raise_for_status()

                with open(local_path, "wb") as f:
                    async for chunk in r.aiter_bytes(chunk_size=512):
                        f.write(chunk)

    async def _wait(self, seconds: int):
        await asyncio.sleep(seconds)

    async def download_result(self, resp_or_url, local_path=None, **kwargs):
        """下载外置到对象存储的任务结果。

        - resp_or_url：check 响应 dict，或直接给预签名下载地址
        - local_path：给定时流式保存到该文件并返回路径；否则解析 JSON 返回
        """
        url = self._absolute_url(self._extract_result_url(resp_or_url))
        params = self._prepare_req_params(
            tries=kwargs.get("tries"),
            delay=kwargs.get("delay"),
            req_timeout=kwargs.get("req_timeout"),
            logger=kwargs.get("logger"),
            log_prefix=kwargs.get("log_prefix"),
            simple_error_log=kwargs.get("simple_error_log"),
        )

        result = None
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(params["tries"]),
            wait=wait_fixed(params["delay"]),
            retry=retry_if_exception_type((httpx.HTTPStatusError, httpx.RequestError)),
        ):
            with attempt:
                req_start = time.time()
                try:
                    # 预签名地址自带鉴权，不能带 Basic 凭据（会破坏签名）
                    async with httpx.AsyncClient(
                        timeout=params["req_timeout"],
                        verify=self.verify_ssl,
                        trust_env=False,
                    ) as client:
                        transfer = ""
                        if local_path is None:
                            r = await client.get(url)
                            r.raise_for_status()
                            result = r.json()
                            size = len(r.content)
                            transfer = self._transfer_hint(r.headers)
                        else:
                            async with client.stream("GET", url) as r:
                                r.raise_for_status()
                                transfer = self._transfer_hint(r.headers)
                                with open(local_path, "wb") as f:
                                    async for chunk in r.aiter_bytes(64 * 1024):
                                        f.write(chunk)
                            result = local_path
                            size = os.path.getsize(local_path)

                    params["logger"].debug(
                        f"{params['log_prefix']}: download_result url={url} "
                        f"cost={round(time.time() - req_start)}s {transfer}"
                    )
                    # size 是解压后的真实内容大小，与 check 响应里的 size_bytes 同口径
                    params["logger"].debug(
                        f"{params['log_prefix']}: download_result done "
                        f"url={url} size={size}"
                    )
                except Exception as e:
                    error = (
                        str(e)
                        if params["simple_error_log"]
                        else traceback.format_exc()
                    )
                    params["logger"].info(
                        f"{params['log_prefix']}: download_result url={url} "
                        f"cost={round(time.time() - req_start)}s error={error}"
                    )
                    raise e

        return result

    async def resolve_result(self, resp, **kwargs):
        """与 ``BaseManager.resolve_result`` 同语义，外置结果改为异步下载。"""
        result_type, is_legacy = self._parse_result_type(resp)
        if is_legacy:
            self.logger.warning(
                f"{self.log_prefix}: 响应缺少 result_type 字段（服务端疑似旧版本），"
                "已按内联结果处理；请尽快升级服务端以支持结果外置"
            )
            return resp["result"]
        if result_type != self.RESULT_TYPE_S3:
            return resp["result"]

        reference = self.extract_result_reference(resp)
        self.logger.debug(
            f"{self.log_prefix}: result is offloaded "
            f"(size_bytes={reference.get('size_bytes')}), downloading..."
        )
        return await self.download_result(self._extract_result_url(resp), **kwargs)

    async def run(self, task_name: str, params: dict, **kwargs) -> dict:
        return await self._req(path=f"/run/{task_name}", data=params, **kwargs)

    async def create_task(self, task_name: str, params: dict, **kwargs) -> dict:
        log_prefix = kwargs.get("log_prefix", self.log_prefix)
        self.logger.debug(f"{log_prefix}: task creating...")
        return await self._req(path=f"/create/{task_name}", data=params, **kwargs)

    async def check(
        self, task_name, result_id: str, resolve_result: bool = True, **kwargs
    ) -> dict:
        """查询任务状态与结果。

        语义与 ``Manager.check`` 一致：始终返回完整响应，默认在任务成功且结果
        已外置时把 ``result`` 就地替换成下载并解析后的真实结果；任务未结束时
        原样返回，仍可用 ``resp["state"]`` 判断状态。
        """
        resp = await self._req(
            path=f"/check/{task_name}",
            data={"result_id": result_id},
            method="g",
            **kwargs,
        )
        log_prefix = kwargs.get("log_prefix", self.log_prefix)
        self.logger.debug(f"{log_prefix}: check task: {resp['state']}")
        if resolve_result and resp["state"] == "SUCCESS":
            resolved = await self.resolve_result(resp, **kwargs)
            # 只有外置结果会下载出新对象；内联时 resolve_result 返回的就是原对象
            if resolved is not resp["result"]:
                resp = {
                    **resp,
                    "result": resolved,
                    "result_type": self.RESULT_TYPE_JSON,
                }
        return resp

    async def upload(self, file_path, **kwargs) -> str:
        return (await self._req("/upload", method="p", file=file_path, **kwargs))[
            "file_name"
        ]

    async def revoke(self, result_id: str, **kwargs) -> dict:
        return await self._req(path="/revoke", data={"result_id": result_id}, **kwargs)

    async def create_and_wait_result(
        self,
        task_name: str,
        params: dict,
        check_gap: int = 15,
        resolve_result: bool = True,
        **kwargs,
    ) -> dict:
        """创建任务并等待结果。

        resolve_result=True（默认）时，外置到对象存储的结果会被自动下载后返回，
        调用方拿到的始终是真实结果；设为 False 则返回原始 result 字段。
        """
        start = time.time()
        log_prefix = kwargs.get("log_prefix", self.log_prefix)

        resp = await self.create_task(task_name, params, **kwargs)
        self.logger.info(
            f"{log_prefix}: cost: {time.time() - start} create_task resp: {resp}"
        )

        while True:
            # 内部一律不解析，是否解析由本方法的 resolve_result 决定
            resp = await self.check(
                task_name, result_id=resp["id"], resolve_result=False, **kwargs
            )
            self.logger.debug(f"{log_prefix}: resp={resp}")

            if resp["state"] == "FAILURE":
                self.logger.info(f"{log_prefix}: cost: {time.time() - start}")
                raise Exception(f"task: {resp['result']}")

            elif resp["state"] == "REVOKED":
                # 被撤销的任务不会再产生结果，不能继续等下去
                self.logger.info(f"{log_prefix}: cost: {time.time() - start}")
                raise Exception(f"task revoked: {resp['result']}")

            elif resp["state"] == "SUCCESS":
                self.logger.info(f"{log_prefix}: cost: {time.time() - start}")
                if resolve_result:
                    return await self.resolve_result(resp, **kwargs)
                return resp["result"]

            await self._wait(check_gap)
