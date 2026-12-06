"""测试版构建开关与嵌入公钥

日常开发/正式构建：BETA=False，授权门完全不生效。
make_beta.py 打测试包时自动改写本文件（BETA=True + 注入公钥），打包后恢复。
请勿手工修改——手工开启 BETA 又没有公钥，软件会拒绝运行。
"""
BETA = False
PUBLIC_KEY_B64 = ""   # Ed25519 公钥（base64），make_beta.py 打包时注入
