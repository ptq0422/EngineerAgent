## 装配证据
零件 targets 填参数表中本件的 target 原文。分组实例数用各成员的 instance_groups 登记共同组名，例如前盖和后盖均填端盖。总数按装配树，不能拿零件文件数或计划数量代替。
assembly.interfaces 按参数 ID 分别绑定每一对静态关系和端面坐标。间隙左孔右轴，区分直径差和单边间隙。同轴、共面、距离、平行、垂直按两侧零件 ID 和局部轴选面。重复件须核实实例。measurement_id 只限定已确认的局部特征。plane_position 的左侧按局部轴选 plane_min 或 plane_max。两相邻同轴阶梯共用的唯一台肩面用 plane_shoulder，不限于凸台特征。禁止按目标数值挑面。必须由程序核验引用版本、配置及刚体变换后比较，不能直接相减两个零件的局部坐标。
静态同心不证明轴向固定或滑动。行程、姿态和多状态分别保留。

## 机构运动
有直线、转动、螺旋或联动要求时优先采用多零件工作流，提交 assembly.motions。每个独立驱动单列。driver 为运动件，reference 为静止参考件，axis、pivot_mm 使用总装坐标，direction 为正负方向。start、end、initial 以 mm 或 deg 表示，initial 是保存的初态。真实行程限位设 limit=true，选择零位重合基准。自由转轴可做一圈取样，必须标为检查范围，不附加角度限位。传动需填 coupling、follower，保留齿数、导程及方向依据。缺关键工况时先澄清，禁止用目标尺寸反推初态。
每个动态参数 ID 绑定到 checks。缩回、伸出等特定姿态填 at 数组。行程用 travel，原生限位范围用 limits，总装外包长度用 size，边界用 bounds，驱动读数用 position，干涉用 interference。端面、间隙和同心等用 interface，另填同 ID 的 interfaces，不能合并多对关系。全程项 at 留空。角度、行程与受力分开，采样无干涉只覆盖实测位置。
每一姿态自动读取驱动件与 reference 的最近表面距离。若要求另一对，指定 clearance_part，最小表面间隙测项用 clearance。它不同于孔轴名义直径差或单边设计间隙。
传动优先以主动轮或螺杆为 driver，gear 的第一实体对应分子、第二实体对应分母。follower_axis 填从动轮轴或齿条运动轴，按传动比增加 samples，确保从动轮相邻转角小于 180°。从动件检测核对运动幅值，方向另按有符号读数核对。
运动零位与配合基准不重合时，datum_offset 等于运动零位两选定基准的有向配合读数。原生上下界和初值均加同一偏移，需有明确装配基准和正方向依据。例如零位距离为 20 mm，位移范围 0～100 mm，选择相应端面建立距离 20～120 mm 的限位。
