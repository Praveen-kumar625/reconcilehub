from models import ServiceError
from service import ReconciliationService


def dispatch(service, method, path, body=None, key=None):
    try:
        if path == "/invoices":
            if method == "POST":
                if (
                    not isinstance(body, dict)
                    or "invoices" not in body
                    or not isinstance(body["invoices"], list)
                ):
                    return 400, {"error": "invalid_input"}
                return service.register_invoices(body["invoices"])
            if method == "GET":
                return service.list_invoices()
            return 405, {"error": "method_not_allowed"}

        if path == "/payment-batches":
            if method != "POST":
                return 405, {"error": "method_not_allowed"}
            if type(body) is not dict or set(body) != {"payments"}:
                return 400, {"error": "invalid_input"}
            return service.reconcile_batch(body["payments"])

        if path == "/payments":
            if method == "POST":
                if (
                    not isinstance(body, dict)
                    or "payment" not in body
                    or not isinstance(body["payment"], str)
                ):
                    return 400, {"error": "invalid_input"}
                forgiveness = body.get("forgiveness", 0)
                if not isinstance(forgiveness, int) or isinstance(forgiveness, bool):
                    return 400, {"error": "invalid_input"}
                return service.reconcile_payment(
                    body["payment"], forgiveness=forgiveness, key=key
                )
            return 405, {"error": "method_not_allowed"}

        return 404, {"error": "not_found"}
    except ServiceError as error:
        return error.status, {"error": error.code}
    except (ValueError, TypeError):
        return 400, {"error": "invalid_input"}


def demo_service():
    return ReconciliationService()
