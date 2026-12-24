from dataclasses import dataclass, field

import pytest

from syng.validated_dataclass import ValidatedDataClass


@dataclass
class DataClass(ValidatedDataClass):
    str_field: str
    int_field: int
    list_field: list[int]
    dict_field: dict[str, int]
    optional_str_field: str | None
    optional_list_field: list[int] | None
    field_not_in_init: str = field(init=False)


def test_validated_dataclass_correct() -> None:
    # given
    @dataclass
    class SingleStrClass(ValidatedDataClass):
        str_field: str

    data = {"str_field": "str"}
    expected = SingleStrClass(str_field="str")

    # when
    result = SingleStrClass.deserialize(data)

    # then
    assert expected == result


def test_validated_dataclass_wrong_type() -> None:
    # given
    @dataclass
    class SingleStrClass(ValidatedDataClass):
        str_field: str

    data = {"str_field": 3}

    # when
    with pytest.raises(TypeError):
        _ = SingleStrClass.deserialize(data)


def test_validated_dataclass_missing() -> None:
    # given
    @dataclass
    class SingleStrClass(ValidatedDataClass):
        str_field: str

    data: dict[str, str] = {}

    # when
    with pytest.raises(KeyError):
        _ = SingleStrClass.deserialize(data)


def test_validated_dataclass_union_a() -> None:
    # given
    @dataclass
    class SingleIntStrClass(ValidatedDataClass):
        int_str_field: int | str

    data = {"int_str_field": "1"}
    expected = SingleIntStrClass(int_str_field="1")

    # when
    result = SingleIntStrClass.deserialize(data)

    # then

    assert result == expected


def test_validated_dataclass_union_b() -> None:
    # given
    @dataclass
    class SingleIntStrClass(ValidatedDataClass):
        int_str_field: int | str

    data = {"int_str_field": 1}
    expected = SingleIntStrClass(int_str_field=1)

    # when
    result = SingleIntStrClass.deserialize(data)

    # then

    assert result == expected


def test_validated_dataclass_union_c() -> None:
    # given
    @dataclass
    class SingleIntStrClass(ValidatedDataClass):
        int_str_field: int | str

    data = {"int_str_field": 1.3}

    # when
    with pytest.raises(TypeError):
        _ = SingleIntStrClass.deserialize(data)


def test_validated_dataclass_union_three() -> None:
    # given
    @dataclass
    class SingleIntStrFloatClass(ValidatedDataClass):
        int_str_float_field: int | str | float

    data = {"int_str_float_field": 1.3}
    expected = SingleIntStrFloatClass(int_str_float_field=1.3)

    # when
    result = SingleIntStrFloatClass.deserialize(data)

    # then

    assert result == expected


def test_validated_dataclass_optional_a() -> None:
    # given
    @dataclass
    class SingleOptionalStrClass(ValidatedDataClass):
        optional_str_field: None | str

    data = {"optional_str_field": None}
    expected = SingleOptionalStrClass(None)

    # when
    result = SingleOptionalStrClass.deserialize(data)

    # then
    assert result == expected


def test_validated_dataclass_optional_b() -> None:
    # given
    @dataclass
    class SingleOptionalStrClass(ValidatedDataClass):
        optional_str_field: None | str

    data = {"optional_str_field": "str"}
    expected = SingleOptionalStrClass("str")

    # when
    result = SingleOptionalStrClass.deserialize(data)

    # then
    assert result == expected


def test_validated_dataclass_list() -> None:
    # given
    @dataclass
    class SingleListStrClass(ValidatedDataClass):
        list_str_field: list[str]

    data = {"list_str_field": ["1"]}
    expected = SingleListStrClass(list_str_field=["1"])

    # when
    result = SingleListStrClass.deserialize(data)

    # then
    assert result == expected


def test_validated_dataclass_list_mixed() -> None:
    # given
    @dataclass
    class SingleListStrClass(ValidatedDataClass):
        list_str_field: list[str]

    data = {"list_str_field": ["1", 2]}

    # when
    with pytest.raises(TypeError):
        _ = SingleListStrClass.deserialize(data)


def test_validated_missing_default() -> None:
    # given
    @dataclass
    class SingleStrClass(ValidatedDataClass):
        str_field: str = field(default="3")

    data: dict[str, str] = {}
    expected = SingleStrClass(str_field="3")

    # when
    result = SingleStrClass.deserialize(data)

    # then
    assert result == expected
