#pragma once
// Linux / C++17. Construct and destroy on the same control thread, outside its timed loop.
// Already running threads retain their mask. Threads started inside the scope inherit the new one.
#include <sched.h>
#include <cerrno>
#include <stdexcept>
#include <system_error>
namespace franka_lab {
class ScopedCpu final {
 public:
  explicit ScopedCpu(int cpu) {
    if (sched_getaffinity(0, sizeof(saved_), &saved_) != 0)
      throw std::system_error(errno, std::generic_category(), "sched_getaffinity");
    if (cpu < 0 || cpu >= CPU_SETSIZE || !CPU_ISSET(cpu, &saved_))
      throw std::invalid_argument("Requested CPU is outside this thread's allowed CPUs");
    cpu_set_t single;
    CPU_ZERO(&single);
    CPU_SET(cpu, &single);
    if (sched_setaffinity(0, sizeof(single), &single) != 0)
      throw std::system_error(errno, std::generic_category(), "sched_setaffinity");
  }
  ScopedCpu(const ScopedCpu&) = delete;
  ScopedCpu& operator=(const ScopedCpu&) = delete;
  std::error_code restore() noexcept {
    if (active_ && sched_setaffinity(0, sizeof(saved_), &saved_) != 0)
      return {errno, std::generic_category()};
    active_ = false;
    return {};
  }
  ~ScopedCpu() noexcept { (void)restore(); }
 private:
  cpu_set_t saved_{};
  bool active_ = true;
};
}  // namespace franka_lab
