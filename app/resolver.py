"""Runtime subset of FieldTrace resolver."""
import re
IDENT = re.compile(r'[a-zA-Z][a-zA-Z0-9_]*')
LINK = re.compile(r'连表|连接|相连|关联到|关联条件|关联路径|怎么关联|如何关联|怎么连|如何连|怎么把.+连|经.+(?:查|找|到)|从.+(?:到|追|经|反查)|join',re.I)
