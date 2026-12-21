"""测试入口：默认跳过 .env，配置只来自显式环境变量或默认值。

真实配置由可信的本地运行器注入；测试进程不读取 .env，
测试输出、日志与产物也不打印任何变量值。
"""

import os

# 在导入 sqlmate 之前设置；Settings() 实例化时按该开关决定是否读 .env。
os.environ["SQLMATE_SKIP_DOTENV"] = "1"
