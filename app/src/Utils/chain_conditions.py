"""工作流条件可读取的元数据和比较操作。"""

import operator


CONDITION_FIELDS = {
    "height", "width", "duration", "has_audio", "video_codec", "file_size_mb", "detected_language",
}
CONDITION_OPERATORS = {
    "eq": operator.eq,
    "ne": operator.ne,
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
}


def evaluate_condition(params, video_info):
    field = params["field"]
    if field not in CONDITION_FIELDS:
        raise ValueError(f"未知条件字段：{field}")
    compare = CONDITION_OPERATORS[params["operator"]]
    actual = video_info.get(field)
    if actual is None and field == "file_size_mb":
        actual = video_info.get("size_mb")
    if actual is None:
        actual = params.get(field)
    if actual is None:
        return False
    try:
        return compare(actual, params["value"])
    except TypeError:
        return False
