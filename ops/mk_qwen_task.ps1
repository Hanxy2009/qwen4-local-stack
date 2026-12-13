$tr = 'C:\PROGRA~1\Python312\pythonw.exe C:\Users\WU\bin\qwen4api\qwen_hourly_ops.py'
& schtasks.exe /create /tn Qwen_HourlyOps /tr $tr /sc hourly /mo 1 /st 00:10 /ru WU /it /f
