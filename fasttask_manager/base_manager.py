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

    def check(self, task_name, result_id: str, resolve_result: bool = True, **kwargs) -> dict:
        raise NotImplementedError("check must be implemented by subclass")

    def upload(self, file_path, **kwargs) -> str:
        raise NotImplementedError("upload must be implemented by subclass")

    def revoke(self, result_id: str, **kwargs) -> dict:
        raise NotImplementedError("revoke must be implemented by subclass")

    # ------------------------------------------------------------------ #
    # 结果解析：兼容任务结果被外置到对象存储的情况
    # ------------------------------------------------------------------ #
    @staticmethod
    def _parse_result_type(resp):
        """解析响应里的 ``result_type``，返回 ``(result_type, is_legacy)``。

        - 取值合法：``("json" / "s3" / "text", False)``
        - 字段缺失：返回 ``(None, True)``，由调用方告警并按旧版服务端处理
        - 取值未知或响应不是 dict：直接报错（客户端与服务端版本不匹配；
          静默按内联处理会把引用对象或错误文本当成任务结果）
        """
        if not isinstance(resp, dict):
            raise TypeError(f"check 响应必须是 dict，实际为 {type(resp).__name__}")
        result_type = resp.get("result_type")
        if result_type is None:
            return None, True
        if result_type not in (
            BaseManager.RESULT_TYPE_JSON,
            BaseManager.RESULT_TYPE_S3,
            BaseManager.RESULT_TYPE_TEXT,
        ):
            raise ValueError(
                f"未知的 result_type={result_type!r}"
                "（客户端与服务端版本可能不匹配）"
            )
        return result_type, False

    @classmethod
    def extract_result_reference(cls, resp):
        """取出 check 响应中的对象存储引用；非外置结果返回 None。

        只认 ``result_type == "s3"``：这种形态下 ``result`` 必须是引用对象
        （``size_bytes`` / ``sha256`` / ``url`` / ``expires_at``），格式不符直接报错，
        不静默降级成内联结果（那会把引用对象当成任务结果返回）。

        旧版服务端（无 ``result_type`` 字段）返回 None，由调用方按内联处理。
        """
        result_type, _ = cls._parse_result_type(resp)
        if result_type != cls.RESULT_TYPE_S3:
            return None
        if "result" not in resp:
            raise ValueError(f"result_type=s3 但响应里没有 result 字段：{resp!r}")
        result = resp["result"]
        if not isinstance(result, dict):
            raise ValueError(
                "result_type=s3 但 result 不是引用对象"
                f"（是 {type(result).__name__}）：{result!r}"
            )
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
                "外置结果引用里没有下载地址（服务端未返回 url）："
                f"reference={reference!r}；"
                "可重新调用 check 以获取新的下载地址"
            )
        return url

    def _absolute_url(self, url):
        """服务端只返回相对路径（它不需要知道自己的对外地址），这里用服务地址补全。"""
        if url.startswith("/"):
            return f"{self.url}{url}"
        return url

    def resolve_result(self, resp, **kwargs):
        """把 check 响应解析为真实结果。

        按 ``result_type`` 分派：``json`` / ``text`` 直接返回 ``result`` 内容；
        ``s3`` 取引用里的下载地址、下载并解析（任一环节失败直接抛错，不隐短）；
        旧版服务端没有 ``result_type`` 时打印 warning 并按内联结果处理。
        """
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
        return self.download_result(self._extract_result_url(resp), **kwargs)

    def download_result(self, resp_or_url, local_path=None, **kwargs):
        """下载外置到对象存储的任务结果。

        参数：
        - resp_or_url：check 响应 dict，或直接给预签名下载地址
        - local_path：给定时保存到该文件并返回路径；否则解析 JSON 后返回
        """
        raise NotImplementedError("download_result must be implemented by subclass")

    @staticmethod
    def _transfer_hint(headers):
        """日志用：本次下载的传输形态（编码 + 传输字节数）。

        ``transferred`` 是**传输层**的字节数：服务端开启传输压缩时它是压缩后的长度，
        流式压缩（分块传输）时甚至拿不到（显示 ``chunked``），因此不能当结果大小用。
        结果大小看下载完成后的 ``size``，那是解压后的真实字节数，与 ``size_bytes``
        同一口径。
        """
        encoding = headers.get("content-encoding") or "identity"
        length = headers.get("content-length") or "chunked"
        return f"encoding={encoding} transferred={length}"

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
