"""지금 쓰는 실제 추론(app/model.py)을 Backend 모양으로 감싼다. 추론 코드는 app/model.py에 그대로 둔다."""
from __future__ import annotations


class TransformersBackend:
    name = "transformers"

    def load(self) -> None:
        self._call("warm_up")

    def predict(self, text: str, model_name: str) -> dict:
        return self._call("predict_detail", text, model_name)

    @staticmethod
    def _call(function: str, *args):
        from app import model  # torch · transformers는 실제로 쓸 때만 올린다

        try:
            return getattr(model, function)(*args)
        except SystemExit as issue:
            # eval/infer.py는 설정 · 스냅샷 확인에 실패하면 SystemExit를 낸다. 그대로 두면 서버 프로세스가 끝날 수 있다
            raise RuntimeError(str(issue)) from issue
