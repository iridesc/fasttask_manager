import time
import logging
import os
from logging import Logger, StreamHandler
from requests.auth import HTTPBasicAuth


class BaseManager:
    # 与 FastTask /check 响应的 result_type 取值保持一致：
    # - json：result 就是任务结果
    # - s3：result 是对象存储引用（含预签名下载地址）
    # - text：result 是错误信息或状态文本
    RESULT_TYPE_JSON = "json"
    RESULT_TYPE_S3 = "s3"
    RESULT_TYPE_TEXT = "text"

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
        req_timeout: int = 30,
        simple_error_log: bool = True,
        verify_ssl: bool = False,
    ) -> None:
        self.protocol = protocol
        self.host = host
        self.port = port
        self.url = f"{self.protocol}://{self.host}:{self.port}{url_base_path}"
        self.tries = tries
        self.delay = delay
        self.log_prefix = (
            log_prefix if log_prefix else f"fasttask_server={self.host}:{self.port}"
        )
        self.auth = HTTPBasicAuth(auth_user, auth_passwd)
        self.req_timeout = req_timeout
        self.simple_error_log = simple_error_log
        self.verify_ssl = verify_ssl

        if logger:
            self.logger = logger
        else:
            self.logger = logging.getLogger(f"fasttask_server_{self.host}:{self.port}")
            if not self.logger.handlers:
                handler = StreamHandler()
                handler.setFormatter(
                    logging.Formatter(
                        f"%(asctime)s - %(name)s - {self.log_prefix} - %(levelname)s - %(message)s"
                    )
                )
                self.logger.addHandler(handler)
                self.logger.setLevel(logging.INFO)

        debug_env = os.environ.get(
            f"{self.__class__.__name__}_DEBUG".upper(), "false"
        ).lower()
        if debug_env in ("true", "1", "yes"):
            self.logger.setLevel(logging.DEBUG)

    def _prepare_req_params(
        self,
        tries=None,
        delay=None,
        req_timeout=None,
        logger=None,
        log_prefix=None,
        simple_error_log=None,
    ):
        return {
            "tries": tries or self.tries,
            "delay": delay or self.delay,
            "req_timeout": req_timeout or self.req_timeout,
            "logger": logger or self.logger,
            "log_prefix": log_prefix or self.log_prefix,
            "simple_error_log": self.simple_error_log
            if simple_error_log is None
            else simple_error_log,
        }

    def _req(self, path, data=None, method="p", file=None, raw_resp=False, **kwargs):
        raise NotImplementedError("_req must be implemented by subclass")

    def _wait(self, seconds: int):
        raise NotImplementedError("_wait must be implemented by subclass")

    def download(self, file_name, local_path, **kwargs):
        raise NotImplementedError("download must be implemented by subclass")

    def run(self, task_name: str, params: dict, **kwargs) -> dict:
        raise NotImplementedError("run must be implemented by subclass")

    def create_task(self, task_name: str, params: dict, **kwargs) -> dict:
        raise NotImplementedError("create_task must be implemented by subclass")

    def check(self, task_name, result_id: str, **kwargs) -> dict:
        raise NotImplementedError("check must be implemented by subclass")

    def upload(self, file_path, **kwargs) -> str:
        raise NotImplementedError("upload must be implemented by subclass")

    def revoke(self, result_id: str, **kwargs) -> dict:
        raise NotImplementedError("revoke must be implemented by subclass")

    # ------------------------------------------------------------------ #
    # 结果解析：兼容任务结果被外置到对象存储的情况
    # ------------------------------------------------------------------ #
    @staticmethod
    def extract_result_reference(resp):
        """取出 check 响应中的对象存储引用；非外置结果返回 None。

        只认 ``result_type``，不要求 ``url`` 一定可用：服务端预签名失败时会返回
        带 ``url_error`` 的引用，这仍然是外置结果，不能当成内联结果使用。
        """
        if not isinstance(resp, dict):
            return None
        if resp.get("result_type") != BaseManager.RESULT_TYPE_S3:
            return None
        result = resp.get("result")
        if not isinstance(result, dict):
            return None
        return result

    @staticmethod
    def _extract_result_url(resp_or_url):
        """从 check 响应或直接给出的地址中取出下载 URL（可能是相对路径）。"""
        if isinstance(resp_or_url, str):
            return resp_or_url
        reference = BaseManager.extract_result_reference(resp_or_url)
        if reference is None:
            raise ValueError(
                "响应中没有可下载的外置结果（result_type 不是 's3'）；"
                "若结果已内联，直接取 result 字段即可"
            )
        url = reference.get("url")
        if not url:
            raise ValueError(
                "外置结果没有可用的下载地址（服务端预签名失败）："
                f"uri={reference.get('uri')!r} "
                f"url_error={reference.get('url_error')!r}；"
                "可重新调用 check 以获取新的下载地址"
            )
        return url

    def _absolute_url(self, url):
        """服务端只返回相对路径（它不需要知道自己的对外地址），这里用服务地址补全。"""
        if url.startswith("/"):
            return f"{self.url}{url}"
        return url

    def resolve_result(self, resp, **kwargs):
        """把 check 响应解析为真实结果；外置结果会自动下载。"""
        reference = self.extract_result_reference(resp)
        if reference is None:
            return resp.get("result") if isinstance(resp, dict) else resp
        self.logger.debug(
            f"{self.log_prefix}: result is offloaded "
            f"({reference.get('uri')}), downloading..."
        )
        return self.download_result(reference["url"], **kwargs)

    def download_result(self, resp_or_url, local_path=None, **kwargs):
        """下载外置到对象存储的任务结果。

        参数：
        - resp_or_url：check 响应 dict，或直接给预签名下载地址
        - local_path：给定时保存到该文件并返回路径；否则解析 JSON 后返回
        """
        raise NotImplementedError("download_result must be implemented by subclass")

    def create_and_wait_result(
        self,
        task_name: str,
        params: dict,
        check_gap: int = 15,
        **kwargs,
    ) -> dict:
        raise NotImplementedError(
            "create_and_wait_result must be implemented by subclass"
        )
