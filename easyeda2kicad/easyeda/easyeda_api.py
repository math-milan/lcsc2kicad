# Global imports
import logging
from typing import Optional

import requests

API_ENDPOINT = "https://easyeda.com/api/products/{lcsc_id}/components"
ENDPOINT_3D_MODEL_STEP = "https://modules.easyeda.com/qAxj6KHrDKw4blvCG8QJPs7Y/{uuid}"
# ENDPOINT_3D_MODEL_STEP found in https://modules.lceda.cn/smt-gl-engine/0.8.22.6032922c/smt-gl-engine.js : points to the bucket containing the step files.

TIMEOUT = 15

# ------------------------------------------------------------


class EasyedaApiError(Exception):
    """Raised when the EasyEDA API cannot be reached or answers unexpectedly."""


class EasyedaApi:
    def __init__(self) -> None:
        # Only encodings that `requests` can decode without extra packages.
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) lcsc-cli",
            "Accept": "application/json, text/plain, */*",
            "Accept-Encoding": "gzip, deflate",
        }

    def get_info_from_easyeda_api(self, lcsc_id: str) -> dict:
        try:
            r = requests.get(
                url=API_ENDPOINT.format(lcsc_id=lcsc_id),
                headers=self.headers,
                timeout=TIMEOUT,
            )
            r.raise_for_status()
            api_response = r.json()
        except requests.RequestException as err:
            raise EasyedaApiError(f"Request failed: {err}") from err
        except ValueError as err:
            raise EasyedaApiError("API did not return valid JSON") from err

        if not api_response or not isinstance(api_response, dict):
            return {}
        if "code" in api_response and api_response.get("success") is False:
            logging.debug(f"{api_response}")
            return {}

        return api_response

    def get_cad_data_of_component(self, lcsc_id: str) -> dict:
        cp_cad_info = self.get_info_from_easyeda_api(lcsc_id=lcsc_id)
        return cp_cad_info.get("result") or {}

    def get_step_3d_model(self, uuid: str) -> Optional[bytes]:
        try:
            r = requests.get(
                url=ENDPOINT_3D_MODEL_STEP.format(uuid=uuid),
                headers={"User-Agent": self.headers["User-Agent"]},
                timeout=TIMEOUT,
            )
        except requests.RequestException as err:
            logging.error(f"3D model (step) request failed: {err}")
            return None
        if r.status_code != requests.codes.ok:
            logging.error(f"No step 3D model data found for uuid:{uuid} on easyeda")
            return None
        return r.content
