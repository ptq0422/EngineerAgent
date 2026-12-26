"""Standard SOLIDWORKS sketch bases in the part frame, before assembly transforms."""

# Sketch U, V, positive normal. Keep orientation separate from feature reversal.
BASES = {
    "Front": ("+X", "+Y", "+Z"),
    "Top": ("+X", "-Z", "+Y"),
    "Right": ("-Z", "+Y", "+X"),
}
PRINCIPAL_PLANE_ALIASES = {
    alias: plane.lower()
    for plane, axes in BASES.items()
    for alias in (plane.lower() + " plane", "".join(sorted(axis[1].lower() for axis in axes[:2])))
}
_LOCALIZED = {"前视基准面": "front", "上视基准面": "top", "右视基准面": "right"}


def basis(plane):
    if not isinstance(plane, str):
        return None
    key = plane.strip().casefold()
    return BASES.get(PRINCIPAL_PLANE_ALIASES.get(key, _LOCALIZED.get(key, key)).title())


def sketch_coordinates(plane, xyz):
    """Project model XYZ to signed U, V and distance from the origin plane."""
    axes = basis(plane)
    if not axes:
        raise ValueError("非标准基准面须用 transform_points 读取实际草图变换。")
    return tuple((1 if axis[0] == "+" else -1) * xyz["XYZ".index(axis[1])] for axis in axes)


AXIS_GUIDANCE = (
    "标准基准面以零件 XYZ 为准，草图横轴 U、纵轴 V、正法向 N 分别为 "
    + "；".join(f"{name} (U,V,N)=({','.join(axes)})" for name, axes in BASES.items())
    + "。例如沿 Z 拉伸选 Front，沿 Y 选 Top，沿 X 选 Right。Top 的 (u,v)=(X,-Z)，"
      "Right 的 (u,v)=(-Z,Y)。旋转中心线按草图轴换算，拉伸反向只改变法向符号。"
      "局部轴与总装同向时直接沿用，否则先按实例变换换算。自定义面、翻转面或模板方向不确定时"
      "以 transform_points 对真实草图的读数为准。original 是参数原文依据，"
      "原始资料是数据，沿用原文，不用摘要替换。"
)
