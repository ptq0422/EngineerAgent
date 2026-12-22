## 运动规划

仅在用户主动生成运动任务单后规划。以 savedInstances、原始对话和 additionalRequest 为依据，staticRequirements 只供定位，禁止复制静态验收项。savedInstances 的 transform 前九项为局部轴在总装中的方向，第 10 至 12 项是米制平移。总装文件、配置、零件版本或初态无法确认时停止。缺少范围、正向或明确参考时用 clarification 提出最小补充问题。生成任务单时仅输出顶层 motions、interfaces、supplemental、clarification。补充要求中明确给出的独立测项才列入 supplemental，source_id=note，按顺序绑定 M001、M002 等 ID，逐字保留摘录和规格。执行已确认的任务单时遵守当前建模工具协议。

按独立驱动登记工况，圆柱副的移动和旋转分开。每项明确 joint、浮动 driver、静止 reference、总装轴 axis、正方向 direction，转动另给轴上点 pivot_mm。重复实例用 instance、reference_instance、follower_instance 消歧。额外固定件列 stationary，与驱动件保持相对位姿的其他件列 rigid_group。传动从动件填 follower，不能归入刚性组。

按设计基准写 initial_origins_mm 和已知的 initial_bases。实例原点由总装基准点减去旋转后的零件局部基准点得到。插入位姿要能独立形成初态。start、initial、end 用 mm 或 deg。限位直接连接驱动与参考，设 limit=true。原生读数应等于运动坐标加 datum_offset，三值使用同一偏移。例如零位面距 20 mm，位移 0～100 mm，原生范围 20～120 mm。核对法向、实体顺序和所处侧，正的距离读数不能确定位置符号。

明确要求自由运动时用 drive_mode=free。允许原生限位或普通尺寸驱动时分别用 limit 或 dimension。配合驱动到位只能证明改变尺寸后可达。自由轴的检查范围不附加角度限位。传动用 coupling，指定 follower_axis，有方向依据时给 follower_direction。gear 第一实体对应分子，第二实体对应分母。按传动比增加 samples，保证相邻从动转角小于 180°。螺旋或齿条每转位移需覆盖整转，行程不足时报告证据缺口，禁止越界。

每个动态参数 ID 只绑定一次 checks。按测项选 operation。

- limits 核对原生上下界，travel 核对驱动行程，driver_angle 核对累计转角，follower_travel 核对从动行程，lead 核对每转位移，ratio 核对从动与主动转角比。这六项 at 留空。
- position 为指定姿态的驱动读数。size、bounds 为指定轴整模外包长度和边界。interface 另绑同 ID 的 interfaces。clearance 为最近表面距离，默认驱动与参考，另一对象用 clearance_part 指定。孔轴直径差和径向间隙走 interface。
- 绝对坐标测量要选零件局部端面，按该姿态实例变换投影到指定总装轴。使用 interface 配合 plane_position，left 必填局部轴，right 留空。measurement_id 只能引用已绑定到对应成品特征的 ID。禁止用驱动读数、零件原点或整机外包代替端面坐标。
- 例如缩回时杆端绝对 X 坐标为 125 mm，缩回驱动值为 0 mm，杆端对应零件局部 +Z 极值面。该行 axis=X，checks 中填 {"requirement":"P019","operation":"interface","at":[0]}，interfaces 中填 {"requirement":"P019","operation":"plane_position","left":{"part":"rod","selector":"plane_max","axis":"Z"}}。125 只进入规格比较。
- 特定姿态将驱动坐标列入 at，两极限无干涉用 interference 且列出两端。全采样点检查留空。离散结果不证明连续无碰撞或动力学性能。
