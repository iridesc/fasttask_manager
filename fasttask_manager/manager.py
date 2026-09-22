import os
import time
import requests
import traceback
from retry import retry
from logging import Logger, StreamHandler
from requests.auth import HTTPBasicAuth

from .base_manager import BaseManager


class Manager(BaseManager):
    def __init__(
        self,
        host: str,
        protocol: str = "http",
        port: int = 80,
        tries: int = 5,
        delay: int = 3,
        logger: Logger = None,
        log_prefix: str = "",
        auth_user: str = "",
        auth_passwd: str = "",
        url_base_path: str = "",
        req_timeout=30,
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
        if not self.verify_ssl:
            import urllib3

            urllib3.disable_warnings()

    def _req(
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

        @retry(tries=params["tries"], delay=params["delay"])
        def req():

            file_handle = open(file, "rb") if file else None
            req_params = {
                "url": f"{self.url}{path}",
                "auth": self.auth,
                "files": None if not file_handle else {"file": file_handle},
                "timeout": params["req_timeout"],
                "verify": self.verify_ssl,
            }

            req_start = time.time()

            try:
                if method == "p":
                    r = requests.post(json=data, **req_params)
                elif method == "g":
                    r = requests.get(params=data, **req_params)
                else:
                    raise Exception("method must be p or g")

                params["logger"].debug(
                    f"{params['log_prefix']}: url={req_params['url']} status_code={r.status_code} cost={round(time.time() - req_start)}s resp_data={r.content[:200] if raw_resp else r.content}"
                )

                r.raise_for_status()
            except Exception as e:
                error = str(e) if params["simple_error_log"] else traceback.format_exc()
                params["logger"].info(
                    f"{params['log_prefix']}: url={req_params['url']} cost={round(time.time() - req_start)}s error={error}"
                )
                raise e
            finally:
                if file_handle is not None:
                    file_handle.close()

            return r if raw_resp else r.json()

        return req()

    def download(
        self,
        file_name,
        local_path,
        tries=None,
        delay=None,
        req_timeout=None,
        logger=None,
        log_prefix=None,
        simple_error_log=None,
    ):
        r = self._req(
            "/download",
            data={"file_name": file_name},
            method="g",
            raw_resp=True,
            tries=tries,
            delay=delay,
            req_timeout=req_timeout,
            logger=logger,
            log_prefix=log_prefix,
            simple_error_log=simple_error_log,
        )
        with open(local_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=512):
                f.write(chunk)

    def _wait(self, seconds: int):
        time.sleep(seconds)

    def download_result(self, resp_or_url, local_path=None, **kwargs):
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

        @retry(tries=params["tries"], delay=params["delay"])
        def fetch():
            req_start = time.time()
            try:
                # 预签名地址自带鉴权，不能带 Basic 凭据（会破坏签名）
                r = requests.get(
                    url,
                    timeout=params["req_timeout"],
                    verify=self.verify_ssl,
                    stream=local_path is not None,
                )
                r.raise_for_status()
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
            params["logger"].debug(
                f"{params['log_prefix']}: download_result url={url} "
                f"cost={round(time.time() - req_start)}s "
                f"{self._transfer_hint(r.headers)}"
            )
            return r

        response = fetch()
        if local_path is None:
            result = response.json()
            size = len(response.content)
        else:
            with open(local_path, "wb") as f:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    f.write(chunk)
            result = local_path
            size = os.path.getsize(local_path)
        # size 是解压后的真实内容大小，与 check 响应里的 size_bytes 同口径
        params["logger"].debug(
            f"{params['log_prefix']}: download_result done url={url} size={size}"
        )
        return result

    def run(self, task_name: str, params: dict, **kwargs) -> dict:
        return self._req(path=f"/run/{task_name}", data=params, **kwargs)

    def create_task(self, task_name: str, params: dict, **kwargs) -> dict:
        log_prefix = kwargs.get("log_prefix", self.log_prefix)
        self.logger.debug(f"{log_prefix}: task creating...")
        return self._req(path=f"/create/{task_name}", data=params, **kwargs)

    def check(
        self, task_name, result_id: str, resolve_result: bool = True, **kwargs
    ) -> dict:
        """查询任务状态与结果。

        始终返回完整响应 ``{result_id, state, result_type, result}``。默认
        （resolve_result=True）在任务成功且结果已外置到对象存储时，会把 ``result``
        就地替换成下载并解析后的真实结果，调用方无需关心外置细节；任务未结束
        时原样返回，仍可用 ``resp["state"]`` 判断状态。

        resolve_result=False 时不做任何解析，``result`` 保持服务端原样
        （外置结果为 ``{size_bytes, sha256, url, expires_at}`` 引用）。
        """
        resp = self._req(
            path=f"/check/{task_name}",
            data={"result_id": result_id},
            method="g",
            **kwargs,
        )
        log_prefix = kwargs.get("log_prefix", self.log_prefix)
        self.logger.debug(f"{log_prefix}: check task: {resp['state']}")
        if resolve_result and resp["state"] == "SUCCESS":
            resolved = self.resolve_result(resp, **kwargs)
            # 只有外置结果会下载出新对象；内联时 resolve_result 返回的就是原对象
            if resolved is not resp["result"]:
                resp = {
                    **resp,
                    "result": resolved,
                    "result_type": self.RESULT_TYPE_JSON,
                }
        return resp

    def upload(self, file_path, **kwargs) -> str:
        return self._req("/upload", method="p", file=file_path, **kwargs)["file_name"]

    def revoke(self, result_id: str, **kwargs) -> dict:
        return self._req(path="/revoke", data={"result_id": result_id}, **kwargs)

    def create_and_wait_result(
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

        resp = self.create_task(task_name, params, **kwargs)
        self.logger.info(
            f"{log_prefix}: cost: {time.time() - start} create_task resp: {resp}"
        )

        while True:
            # 内部一律不解析，是否解析由本方法的 resolve_result 决定
            resp = self.check(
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
                    return self.resolve_result(resp, **kwargs)
                return resp["result"]

            self._wait(check_gap)
