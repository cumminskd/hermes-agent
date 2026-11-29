// Embedded in the remote system-Python probes; no checkout or third-party imports.
// Darwin ps renders argv without quoting, so shlex cannot recover paths with spaces.
export const REMOTE_PROCESS_ARGV_PY = String.raw`
def process_argv(pid):
 if sys.platform=="darwin":
  import ctypes,struct
  libc=ctypes.CDLL(None,use_errno=True)
  sysctl=libc.sysctl
  sysctl.argtypes=[ctypes.POINTER(ctypes.c_int),ctypes.c_uint,ctypes.c_void_p,ctypes.POINTER(ctypes.c_size_t),ctypes.c_void_p,ctypes.c_size_t]
  sysctl.restype=ctypes.c_int
  mib=(ctypes.c_int*3)(1,49,pid) # CTL_KERN, KERN_PROCARGS2
  size=ctypes.c_size_t()
  if sysctl(mib,3,None,ctypes.byref(size),None,0)!=0:raise OSError(ctypes.get_errno(),"KERN_PROCARGS2 size")
  buffer=ctypes.create_string_buffer(size.value)
  if sysctl(mib,3,buffer,ctypes.byref(size),None,0)!=0:raise OSError(ctypes.get_errno(),"KERN_PROCARGS2 read")
  raw=buffer.raw[:size.value]
  argc=struct.unpack_from("i",raw)[0]
  # argc, executable path, NUL padding, then exactly argc NUL-delimited arguments.
  start=raw.index(b"\0",struct.calcsize("i"))+1
  while start<len(raw) and raw[start]==0:start+=1
  parts=raw[start:].split(b"\0")
  if argc<1 or len(parts)<=argc:raise ValueError("incomplete process argv")
  return [part.decode("utf-8","surrogateescape") for part in parts[:argc]]
 raw=open(f"/proc/{pid}/cmdline","rb").read()
 return [part.decode("utf-8","surrogateescape") for part in raw.split(b"\0")[:-1]]
`
