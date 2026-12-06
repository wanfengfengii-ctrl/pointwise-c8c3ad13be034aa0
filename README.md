# 街坊访谈延时播出服务

录音员按原录音顺序送入采访样本。导播在延时窗口内审听原带并删除选段。听众从实播流水继续收听，值班员收场后领取并核对固定回听。

## 运行

需要 Python 3.11，使用标准库与 SQLite。

```sh
python3 -B -m source.service --workspace .radio --port 8080
python3 -B check_project.py
python3 -B demo.py
```

服务只监听 `127.0.0.1`。`check_project.py` 由运行环境提供，完整 unittest 套件也可用 `python3 -B -m unittest discover` 运行。演示启动自己的环回服务，在测试临时目录中提交固定样本和真实请求。工作目录包含 `radio.sqlite3`。停止服务后用同一目录重开时，初始化保留已经录入或办结的所有业务，不自动加载演示样本。

## JSON HTTP 接口

POST 参数放在 JSON 对象中，GET 参数放在查询字符串中。ID 由 1 至 64 个 ASCII 字母、数字、下划线或连字符组成，首字符为字母或数字。数值使用 SQLite 有符号整数范围内的整数。`sample` 是 UTF-8 文本，单次 POST 请求体上限为 65536 字节。

| 方法与路径 | 参数 | 正常结果 |
| --- | --- | --- |
| `POST /program` | `program_id`, `delay` | 登记节目，返回状态、当前拍和审听路径。`delay` 为非负整数。同号同参读取已有节目。 |
| `POST /ingest` | `program_id`, `source_sequence`, `sample` | 写入下一张源帧并返回收录拍。每节目从 1 开始。 |
| `GET /preview` | `program_id`, `start`, `stop` | 返回原录音半开区间 `[start, stop)`，可读未到期及已省略的原帧。 |
| `POST /cut` | `program_id`, `cut_id`, `start`, `stop` | 登记或续办删段。成功签存后返回 `formal`、`played`、`omitted`。结果未查实时返回 `pending`。 |
| `GET /cut_receipt` | `program_id`, `cut_id` | 核回或复领原删段结果。待核响应只有身份、范围和状态。 |
| `POST /tick` | `program_id`, `delivery_id` | 预约并履行一拍。`played` 返回 `event`。`empty` 的 `event` 为空，`next_due_tick` 在有后续到期帧时给出最近到期拍。 |
| `GET /feed` | `program_id`, `first` | 按可听序从 `first` 起读取实际实播，包含节目、源序、样本、收录拍及原投递号。`first` 可取 1 至尾后一位。 |
| `POST /close` | `program_id`, `close_id` | 停止新入带。未结清时返回 `pending` 及待结清原号，办完后同号续办。封存成功返回 `sealed` 及 `replay_id`。 |
| `GET /replay_get` | `replay_id` | 领取固定回听和逐条实播出处。 |

节目拍从 0 开始。未封存的节目首次预约一个投递号时推进一拍，按该计划拍判断是否到期。实际首次履行依照已有实播、实际生效的删段及延时计算重新选帧。旧投递在封存后仍可复领，封存后的新投递得到空结果且时钟不再推进。投递号绑定首次使用它的节目，删段号按节目区分，一个节目使用一个收场号。收场登记后可继续既有删段及投递，待办期间也可逐拍处理剩余录音。新删段须在收场登记前受理。已经收录但从未实播的内容不会进入回听。

错误响应形如 `{"error": "missing_frame", "message": "source range contains a missing frame"}`。参数、范围、听众位置错误为 400。节目、缺帧、未知删段或回听号为 404。同号异参、源序冲突或关闭后受理新入带、新删段为 409。无可播帧、待核和待办是正常业务响应。

## 一天的值班样例

1. 开节目 `P`，延时 2 拍。
2. 在第 0 拍录入源帧 1 至 5。
3. 投递 `D1` 占用第 1 拍，流水仍为空。
4. 审听 `[2,5)`，按顺序读到 2、3、4。
5. 用 `K1` 删 `[2,4)`。正式回执的已播组为空，省略组为 2、3。
6. 用 `D2`、`D3`、`D4` 逐拍得到源帧 1、4、5，分别占用可听序 1、2、3。重投 `D3` 领取源帧 4 的原执。
7. 用 `C1` 收场，确认回听逐条对应实播，保留原回听号。
8. 重开服务，按原回听号读取相同的内容、顺序和原帧出处。

延时、删段、生效后核回及封存的回归使用手动拍、固定原帧和确定的提交顺序。`source/` 管理原带和 HTTP 入口，`buffer/` 管理拍和投递预约，`edit/` 管理导播订单与回执，`air/` 管理实际出声与生效结局，`replay/` 管理收场与回听。
