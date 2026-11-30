"""签到路径 404 时的自动回退。

anyrouter.top 在 2026-11-30 升级到新版 NewAPI，签道路由由 /api/user/sign_in
直接改成 /api/user/checkin，旧路径被 relay 兜底吐成
`{"error":{"message":"Invalid URL (POST /api/user/sign_in)"}}` 的 404。
这既不是 cookie 失效也不是业务失败，脚本必须自己换路径再试一次，
否则每天都会误报「签到失败 · HTTP 404」。
"""

import httpx

from checkin import (
	STATUS_CHECKED_IN,
	STATUS_FAILED,
	_checkin_path_candidates,
	_is_route_missing,
	execute_check_in,
)
from utils.config import ProviderConfig

ROUTE_MISSING_BODY = (
	'{"error":{"message":"Invalid URL (POST /api/user/sign_in)",'
	'"type":"invalid_request_error","param":"","code":""}}'
)

CHECKIN_OK_BODY = '{"success":true,"data":{"quota_awarded":12500000,"checkin_date":"2026-11-30"}}'


def _provider(**kwargs) -> ProviderConfig:
	base = {
		'name': 'anyrouter',
		'domain': 'https://anyrouter.top',
		'sign_in_path': '/api/user/checkin',
		'sign_in_fallback_path': '/api/user/sign_in',
	}
	base.update(kwargs)
	return ProviderConfig(**base)


def _client_returning(routes: dict[str, httpx.Response]) -> tuple[httpx.Client, list[str]]:
	"""按路径返回预设响应，同时记录实际请求过的路径顺序。"""
	seen: list[str] = []

	def handler(request: httpx.Request) -> httpx.Response:
		seen.append(request.url.path)
		return routes.get(request.url.path, httpx.Response(404, text='not found'))

	return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_route_missing_detects_relay_invalid_url():
	assert _is_route_missing(404, ROUTE_MISSING_BODY) is True
	assert _is_route_missing(404, '404 page not found') is True


def test_route_missing_ignores_business_failure():
	"""业务层的 404 不能被当成路由缺失，否则会白试一遍备选路径。"""
	assert _is_route_missing(404, '{"success":false,"message":"资源不存在"}') is False
	assert _is_route_missing(500, ROUTE_MISSING_BODY) is False


def test_candidates_dedupe_and_put_primary_first():
	config = _provider(sign_in_path='/api/user/checkin', sign_in_fallback_path='/api/user/sign_in')
	candidates = _checkin_path_candidates(config)

	assert candidates[0] == '/api/user/checkin'
	assert len(candidates) == len(set(candidates))


def test_candidates_rescue_stale_secret_path():
	"""PROVIDERS secret 里还写死着旧路径时，候选里必须仍包含新路径。"""
	config = _provider(sign_in_path='/api/user/sign_in', sign_in_fallback_path=None)
	candidates = _checkin_path_candidates(config)

	assert candidates[0] == '/api/user/sign_in'
	assert '/api/user/checkin' in candidates


def test_fallback_used_when_primary_route_gone():
	client, seen = _client_returning(
		{
			'/api/user/sign_in': httpx.Response(404, text=ROUTE_MISSING_BODY),
			'/api/user/checkin': httpx.Response(200, text=CHECKIN_OK_BODY),
		}
	)
	config = _provider(sign_in_path='/api/user/sign_in', sign_in_fallback_path='/api/user/checkin')

	outcome = execute_check_in(client, 'any主帐号', config, headers={})

	assert outcome.status == STATUS_CHECKED_IN
	assert seen == ['/api/user/sign_in', '/api/user/checkin']


def test_no_fallback_when_primary_succeeds():
	client, seen = _client_returning({'/api/user/checkin': httpx.Response(200, text=CHECKIN_OK_BODY)})
	config = _provider()

	outcome = execute_check_in(client, 'any主帐号', config, headers={})

	assert outcome.status == STATUS_CHECKED_IN
	assert seen == ['/api/user/checkin']


def test_auth_failure_not_retried_as_route_missing():
	"""401 说明路由在、只是没认证，不能因为「换个路径试试」把请求放大。"""
	client, seen = _client_returning(
		{'/api/user/checkin': httpx.Response(401, text='{"code":"AUTH_UNAUTHORIZED"}')}
	)
	config = _provider()

	outcome = execute_check_in(client, 'any主帐号', config, headers={})

	assert outcome.status == STATUS_FAILED
	assert seen == ['/api/user/checkin']
