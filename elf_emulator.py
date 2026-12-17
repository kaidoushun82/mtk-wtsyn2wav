"""
elf_emulator.py - minimal ARM32 ELF loader on top of Unicorn.

Evolved from the original ELFEmulator:
  * same structure (_load_elf / _load_segments / _load_symbols / _initialize_stack)
  * generic call(name_or_addr, *args) with a proper return trap (LR = STOP_ADDRESS)
    instead of a hard-coded stop address
  * a bump-allocator heap for buffers shared with the emulated code
  * ARM926EJ-S CPU model (the libs are built for ARMv5TEJ)
  * optional tracing hooks (off by default, they are very slow)
"""
import struct

from elftools.elf.elffile import ELFFile
from unicorn import *
from unicorn.arm_const import *

PAGE_SIZE = 0x1000

STACK_BASE = 0x70000000
STACK_SIZE = 0x100000

HEAP_BASE = 0x20000000
HEAP_SIZE = 0x04000000          # 64 MB (lazily committed by the host)

STOP_ADDRESS = 0xDEAD0000       # mapped, never executed: calls "return" here


class EmulationError(RuntimeError):
    """Raised when emulated code faults (bad memory access, invalid insn...)."""


class ELFEmulator:

    def __init__(self, filename, verbose=False):
        self.filename = filename
        self.verbose = verbose

        self.elf = None
        self.uc = None
        self.symbols = {}

        self.instruction_count = 0
        self.memory_reads = 0
        self.memory_writes = 0

        self._heap_ptr = HEAP_BASE
        self._load_elf()

    def _log(self, *a):
        if self.verbose:
            print(*a)

    # ---------------------------------------------------------
    # ELF loading
    # ---------------------------------------------------------

    def _load_elf(self):
        self.file = open(self.filename, "rb")
        self.elf = ELFFile(self.file)

        if self.elf.elfclass != 32:
            raise RuntimeError("Only ELF32 is supported")
        if self.elf.header["e_machine"] != "EM_ARM":
            raise RuntimeError("Only ARM ELF files are supported")

        self.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM | UC_MODE_LITTLE_ENDIAN)
        try:                                   # libs are ARM926EJ-S / ARMv5TEJ
            self.uc.ctl_set_cpu_model(UC_CPU_ARM_926)
        except (UcError, AttributeError) as e:
            print("[ELF] warning: could not select ARM926 CPU model:", e)

        self._log("[ELF] Loading:", self.filename)
        self._load_segments()
        self._load_symbols()
        self._initialize_stack()
        self._initialize_heap()
        self._log("[ELF] Entry point: 0x%08X" % self.elf.header["e_entry"])

    @staticmethod
    def _align_down(value):
        return value & ~(PAGE_SIZE - 1)

    @staticmethod
    def _align_up(value):
        return (value + PAGE_SIZE - 1) & ~(PAGE_SIZE - 1)

    def _map_range(self, start, end):
        """Map [start,end) page-aligned, skipping pages that are already mapped."""
        mapped = [(b, e + 1) for b, e, _ in self.uc.mem_regions()]
        cur = start
        while cur < end:
            hit = next(((b, e) for b, e in mapped if b <= cur < e), None)
            if hit:
                cur = hit[1]
                continue
            nxt = min([b for b, _ in mapped if b > cur] + [end])
            self.uc.mem_map(cur, nxt - cur, UC_PROT_ALL)
            cur = nxt

    def _load_segments(self):
        for segment in self.elf.iter_segments():
            if segment["p_type"] != "PT_LOAD":
                continue
            address = segment["p_vaddr"]
            mem_size = segment["p_memsz"]
            file_size = segment["p_filesz"]
            if mem_size == 0:
                continue

            self._map_range(self._align_down(address),
                            self._align_up(address + mem_size))

            data = segment.data()
            if data:
                self.uc.mem_write(address, data)
            if mem_size > file_size:                       # .bss
                self.uc.mem_write(address + file_size,
                                  b"\x00" * (mem_size - file_size))

            self._log("[ELF] Segment: 0x%08X - 0x%08X (%X bytes)" %
                      (address, address + mem_size, mem_size))

    # ---------------------------------------------------------
    # Symbol resolution
    # ---------------------------------------------------------

    def _load_symbols(self):
        for section in self.elf.iter_sections():
            if section["sh_type"] not in ("SHT_SYMTAB", "SHT_DYNSYM"):
                continue
            for symbol in section.iter_symbols():
                if symbol.name and symbol["st_value"]:
                    self.symbols[symbol.name] = {
                        "address": symbol["st_value"],   # bit0 set => Thumb
                        "size": symbol["st_size"],
                        "type": symbol["st_info"]["type"],
                    }

    def get_function(self, name):
        if name not in self.symbols:
            raise RuntimeError("Function not found: " + name)
        return self.symbols[name]["address"]

    def get_symbol_range(self, name):
        s = self.symbols[name]
        start = s["address"] & ~1
        return start, start + s["size"]

    # ---------------------------------------------------------
    # Stack / heap
    # ---------------------------------------------------------

    def _initialize_stack(self):
        self.uc.mem_map(STACK_BASE, STACK_SIZE, UC_PROT_ALL)
        self.stack_top = STACK_BASE + STACK_SIZE - 0x100
        self.uc.reg_write(UC_ARM_REG_SP, self.stack_top)

    def _initialize_heap(self):
        self.uc.mem_map(HEAP_BASE, HEAP_SIZE, UC_PROT_ALL)
        self.uc.mem_map(STOP_ADDRESS, PAGE_SIZE, UC_PROT_ALL)

    def alloc(self, size, align=16):
        """Bump-allocate `size` zeroed bytes of emulated memory."""
        ptr = (self._heap_ptr + align - 1) & ~(align - 1)
        if ptr + size > HEAP_BASE + HEAP_SIZE:
            raise MemoryError("emulated heap exhausted")
        self._heap_ptr = ptr + size
        return ptr

    def alloc_bytes(self, data, align=16):
        ptr = self.alloc(len(data), align)
        self.uc.mem_write(ptr, bytes(data))
        return ptr

    def read(self, addr, size):
        return bytes(self.uc.mem_read(addr, size))

    def write(self, addr, data):
        self.uc.mem_write(addr, bytes(data))

    def read_u32(self, addr):
        return struct.unpack("<I", self.read(addr, 4))[0]

    def read_s32(self, addr):
        return struct.unpack("<i", self.read(addr, 4))[0]

    def write_u32(self, addr, value):
        self.write(addr, struct.pack("<I", value & 0xFFFFFFFF))

    # ---------------------------------------------------------
    # Optional tracing (slow!)
    # ---------------------------------------------------------

    def enable_trace(self, code=False, mem=False):
        if code:
            self.uc.hook_add(UC_HOOK_CODE, self._hook_code)
        if mem:
            self.uc.hook_add(UC_HOOK_MEM_READ, self._hook_memory_read)
            self.uc.hook_add(UC_HOOK_MEM_WRITE, self._hook_memory_write)
        self.uc.hook_add(UC_HOOK_MEM_INVALID, self._hook_memory_error)

    def _hook_code(self, uc, address, size, user_data):
        self.instruction_count += 1
        print("[EXEC ] 0x%08X (%d bytes)" % (address, size))

    def _hook_memory_read(self, uc, access, address, size, value, user_data):
        self.memory_reads += 1
        print("Read at", hex(address), size, "pc", hex(uc.reg_read(UC_ARM_REG_PC)),
              "lr", hex(uc.reg_read(UC_ARM_REG_LR)))

    def _hook_memory_write(self, uc, access, address, size, value, user_data):
        self.memory_writes += 1
        print("Write at", hex(address), size, hex(value))

    def _hook_memory_error(self, uc, access, address, size, value, data):
        print("Mem error at", hex(address), size, "pc", hex(uc.reg_read(UC_ARM_REG_PC)),
              "lr", hex(uc.reg_read(UC_ARM_REG_LR)))
        return False

    # ---------------------------------------------------------
    # Execution
    # ---------------------------------------------------------

    def call(self, target, *args, max_insns=0):
        """
        Call an emulated function (symbol name or address) following the
        AAPCS: r0-r3 = first four args, remaining args on the stack.
        Returns r0 as an unsigned 32-bit value.
        """
        address = self.get_function(target) if isinstance(target, str) else target

        sp = self.stack_top
        stack_args = args[4:]
        if stack_args:
            sp -= (len(stack_args) * 4 + 7) & ~7            # keep SP 8-byte aligned
            for i, arg in enumerate(stack_args):
                self.uc.mem_write(sp + i * 4, struct.pack("<I", arg & 0xFFFFFFFF))
        self.uc.reg_write(UC_ARM_REG_SP, sp)

        for i, arg in enumerate(args[:4]):
            self.uc.reg_write(UC_ARM_REG_R0 + i, arg & 0xFFFFFFFF)

        # STOP_ADDRESS is even: returning to it (bx lr / pop {pc}) lands in ARM state
        self.uc.reg_write(UC_ARM_REG_LR, STOP_ADDRESS)

        # An odd `address` makes Unicorn start in Thumb state.
        try:
            self.uc.emu_start(address, STOP_ADDRESS, 0, max_insns)
        except UcError as e:
            pc = self.uc.reg_read(UC_ARM_REG_PC)
            lr = self.uc.reg_read(UC_ARM_REG_LR)
            raise EmulationError(
                "%s while running %s: pc=%s (%s) lr=%s (%s)" % (
                    e, target if isinstance(target, str) else hex(target),
                    hex(pc), self.symbol_at(pc), hex(lr), self.symbol_at(lr))) from None
        return self.uc.reg_read(UC_ARM_REG_R0)

    def symbol_at(self, addr):
        """Nearest function symbol containing `addr` (for diagnostics)."""
        best = None
        for name, s in self.symbols.items():
            start = s["address"] & ~1
            if s["type"] == "STT_FUNC" and start <= addr < start + max(s["size"], 1):
                best = "%s+0x%x" % (name, addr - start)
                break
        return best or "?"

    # ---------------------------------------------------------
    # Hook: fast-forward empty busy-wait loops (see render_midi.py)
    # ---------------------------------------------------------

    def fast_forward_thumb_spin_loops(self, function_name):
        """
        Find the Thumb pattern
              movs r0,#1 ; lsls rX,r0,#31 ; adds r0,#1 ; cmp r0,r6 ; blt <back>
        (an empty counting loop) inside `function_name` and make each loop exit
        after one iteration.  Returns the number of loops patched (hooked).
        """
        import re
        start, end = self.get_symbol_range(function_name)
        code = self.read(start, end - start)
        pat = re.compile(rb"\x01\x20[\xc0-\xc7]\x07\x40\x1c\xb0\x42\xfb\xdb")
        count = 0
        for m in pat.finditer(code):
            body = start + m.start() + 2           # the `lsls` (first loop-body insn)
            self.uc.hook_add(UC_HOOK_CODE, self._spin_skip, None, body, body)
            count += 1
        return count

    @staticmethod
    def _spin_skip(uc, address, size, user_data):
        # loop is `do { ... r0++ } while (r0 < r6)`: arrange for it to end after 1 pass
        uc.reg_write(UC_ARM_REG_R0, (uc.reg_read(UC_ARM_REG_R6) - 1) & 0xFFFFFFFF)
