from fastapi import Request

from us_stock_quant.application.container import Container


def get_container(request: Request) -> Container:
    return request.app.state.container
