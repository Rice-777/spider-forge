import random

from store.store_utils import INDEX_AUTH, get_client


def get_auth_by_name(_auth_name):
    """按名称随机取一条**有效**授权（名称精确匹配；没有返回 `{}`）。

    同名可以有多条有效授权（`sf_auth` 的 `_id` 是 ES 自动生成的），
    `size=1000` 保证候选都参与随机，不被默认的 10 条截断。
    """
    query = {
        'bool': {
            'filter': [
                {'term': {'is_valid': True}},
                {'term': {'name': str(_auth_name).strip()}},
            ]
        }
    }
    resp = get_client().search(index=INDEX_AUTH, query=query, size=1000)
    ret = [{'_id': hit['_id'], **hit['_source']} for hit in resp['hits']['hits']]
    random.shuffle(ret)
    ret = ret[0] if ret else {}
    if not ret:
        print(f'get auth info failed: 0')
    return ret


def update_auth_by_id(_id, _is_valid=False):
    """把一条授权的 `is_valid` 写成 `_is_valid`（默认 `False` = 标记失效；refresh 后立即可查）。"""
    print('is_valid auth!')
    get_client().update(index=INDEX_AUTH, id=_id,doc={'is_valid': bool(_is_valid)}, refresh=True)
